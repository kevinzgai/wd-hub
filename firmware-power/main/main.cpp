// 功率屏独立固件 · 入口
//
// 两条链路并行，互不干扰：
//   1. WiFi STA → HTTP GET /api/power → LVGL → ST7789（每 2 秒一帧）
//   2. BOOT 按住 → I2S 麦克风 → ws://PC:8767/vokie → Vokie 插件 → 语音输入
//
// 线程约定：LVGL 相关调用全在 lvgl_task 里。按键、取数、语音任务只置标志 / 写快照。
#include <stdio.h>
#include <atomic>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "driver/gpio.h"
#include "sdkconfig.h"

#include "lvgl.h"

#include "board_config.h"
#include "board_display.h"
#include "battery.h"
#include "power_client.h"
#include "power_view.h"
#include "vokie_voice.h"

static const char *TAG = "power-board";

// 按键任务 → LVGL 任务的单向计数（单写单读，int 读写本身是原子的）
// C++26 下 volatile 的 ++/-- 已废弃且被 -Werror=volatile 拦住，用原子量。
static std::atomic<int> s_short_press{0};
// 「语音未连接」临时提示的截止时刻（毫秒，0 表示不显示）。
static std::atomic<int64_t> s_voice_hint_until{0};

// 按住多久算「长按录音」。低于这个值松手 = 短按（切版式）。
// 原来 150 ms 太短：一次普通点击的物理按压常见 120~200 ms，会直接被当成录音。
// 提到 400 ms 后，"点一下"稳定归到短按，录音必须真的按住。
constexpr int kRecHoldMs = 400;
// 去抖门槛：通过后才开始预滚采集（等效于点击的最短有效按压）。
constexpr int kDebounceMs = 40;

static int64_t now_ms(void)
{
    return (int64_t)(esp_timer_get_time() / 1000);
}

// ---------------------------------------------------------------- 熄屏 / 变暗
// 电池供电时背光是最大单项负载（80% 亮度约 25 mA）。空闲分两级降下去：
// 先变暗（还看得见，走过去瞄一眼就够），再彻底关掉。
// 两级都不碰无线、不改协议，是这台设备成本最低的省电手段。
enum screen_stage { SCR_ON = 0, SCR_DIM, SCR_OFF };

static std::atomic<int64_t> s_last_active_ms{0};
static std::atomic<int>     s_screen{SCR_ON};

static int screen_backlight_for(int stage)
{
    if (stage == SCR_OFF) return 0;
    if (stage == SCR_DIM) return CONFIG_POWER_DIM_BACKLIGHT;
    return CONFIG_POWER_BACKLIGHT;
}

static void screen_set(int stage)
{
    int prev = s_screen.exchange(stage);
    if (prev == stage) return;
    board_display_backlight_set(screen_backlight_for(stage));
    ESP_LOGI(TAG, "屏幕%s（空闲超时，背光 %d%%）",
             stage == SCR_OFF ? "熄灭" : (stage == SCR_DIM ? "变暗" : "唤醒"),
             screen_backlight_for(stage));
}

static void screen_wake(void)
{
    s_last_active_ms = now_ms();
    screen_set(SCR_ON);
}

// 有人操作：重置空闲计时。变暗后重新亮起来，不算「刚唤醒」以外的额外动作。
static void touch_activity(void)
{
    s_last_active_ms = now_ms();
    if (s_screen.load() != SCR_ON) screen_set(SCR_ON);
}

static void consume_keys(void)
{
    if (s_short_press > 0) {
        s_short_press--;
        power_view_toggle_compact();
        ESP_LOGI(TAG, "compact=%d", (int)power_view_is_compact());
    }
}

// 语音浮层的状态映射。每 20 ms 调一次，函数内部只在状态/文字变化时才动控件。
static void update_voice_ui(void)
{
    vokie_state_t st = vokie_voice_state();
    int kind = 0;

    if (st == VOKIE_REC) {
        power_view_set_voice(1, vokie_voice_rec_ms());
        return;
    }
    if (st == VOKIE_SENT) {
        kind = 2;
    } else if (st == VOKIE_FAIL) {
        kind = 3;
    } else if (now_ms() < s_voice_hint_until.load()) {
        kind = 3;   // 用户按了但后台还没连上插件
    }
    power_view_set_voice(kind, 0);
}

static void lvgl_task(void *)
{
    int tick = 0;
    int ui_stage = -1;   // 上次同步给视图层的屏幕档位
    for (;;) {
        consume_keys();
        update_voice_ui();

        const bool recording = (vokie_voice_state() == VOKIE_REC);
        if (recording) touch_activity();   // 录音期间绝不熄屏，否则不知道在录

        const int stage = s_screen.load();

        /* 档位变了才通知视图层。放在这里而不是 screen_set() 里面：
         * screen_set 会被 button_task 调到（按键唤醒那条路），
         * 而视图层只能在 LVGL 任务里碰 —— 跨任务动 LVGL 会踩到绘制中的状态。 */
        if (stage != ui_stage) {
            ui_stage = stage;
            power_view_set_standby(stage);
        }

        if (stage == SCR_OFF) {
            // 熄屏：心跳从 20 ms 放宽到 500 ms，数据刷新和重绘全部停掉。
            // 保留心跳是为了唤醒时 LVGL 的状态机不用重建，代价几乎为零。
            lv_timer_handler();
            vTaskDelay(pdMS_TO_TICKS(500));
            continue;
        }

        // 变暗时没人看细节，60 ms 一帧（≈16fps）足够：数据本来 2 秒才更新一次，
        // 而眼睛眨眼全程 200 ms，用 100 ms 只剩两帧，会变成卡顿的翻页。
        lv_timer_handler();
        vTaskDelay(pdMS_TO_TICKS(stage == SCR_DIM ? 60 : 20));
        if (++tick % 10 == 0) {   // 200ms 刷一次数据，够跟 2s 的采样周期
            power_data_t d;
            power_client_copy(&d);
            battery_state_t bat;
            battery_get(&bat);    // 内部有锁，只拷快照，不会阻塞 LVGL
            power_view_refresh(&d, power_client_wifi_connected(), now_ms(), &bat);
        }

        if (!recording) {
            const int64_t idle = now_ms() - s_last_active_ms.load();
            if (CONFIG_POWER_SCREEN_OFF_MS > 0 && idle >= CONFIG_POWER_SCREEN_OFF_MS) {
                screen_set(SCR_OFF);
            } else if (stage == SCR_ON && CONFIG_POWER_DIM_MS > 0 &&
                       idle >= CONFIG_POWER_DIM_MS) {
                screen_set(SCR_DIM);
            }
        }
    }
}

static void button_task(void *)
{
    gpio_config_t io = {};
    io.pin_bit_mask = 1ULL << BOARD_BTN_BOOT;
    io.mode = GPIO_MODE_INPUT;
    io.pull_up_en = GPIO_PULLUP_ENABLE;
    io.pull_down_en = GPIO_PULLDOWN_DISABLE;
    io.intr_type = GPIO_INTR_DISABLE;
    gpio_config(&io);

    bool prev = false;
    bool rec = false;        // 本次按压是否已经进入录音
    bool armed = false;      // 本次按压是否已开始预滚采集
    bool wake_only = false;  // 本次按压只用于点亮屏幕
    int held_ms = 0;

    for (;;) {
        bool pressed = (gpio_get_level(BOARD_BTN_BOOT) == 0);

        if (pressed) {
            if (!prev) {
                // 先看按下之前是不是暗着/灭着，再记活动 —— touch_activity 会顺手点亮，
                // 顺序反了就永远判不出「唤醒那一下」。
                // 唤醒那一下必须被吞掉：否则暗屏时想看一眼电量，结果顺手切了版式，
                // 长按甚至直接开始录音。
                wake_only = (s_screen.load() != SCR_ON);
                touch_activity();
                if (wake_only) ESP_LOGI(TAG, "按键唤醒屏幕，本次不触发动作");
            }
            held_ms += 20;
            if (!wake_only) {
                // 去抖通过就先开麦做预滚。等长按判定成立再开麦的话，
                // 那 400 ms 里说的话会被整整切掉——短句（「打开空调」）直接没声。
                if (!armed && held_ms >= kDebounceMs) {
                    vokie_voice_arm(true);
                    armed = true;
                }
                if (!rec && held_ms >= kRecHoldMs) {
                    if (vokie_voice_state() == VOKIE_IDLE) {
                        vokie_voice_set_pressed(true);
                        rec = true;
                    } else {
                        // 还没连上插件：给一次可见反馈，不要让人以为按键坏了。
                        s_voice_hint_until = now_ms() + 1500;
                        rec = true;   // 本次按压不再触发短按切换
                    }
                }
            }
        } else {
            if (armed) {
                vokie_voice_arm(false);
                armed = false;
            }
            if (rec) {
                if (vokie_voice_state() == VOKIE_REC) vokie_voice_set_pressed(false);
                rec = false;
            } else if (!wake_only && prev && held_ms >= kDebounceMs) {
                s_short_press++;
            }
            held_ms = 0;
            wake_only = false;
        }

        prev = pressed;
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

extern "C" void app_main(void)
{
    ESP_LOGI(TAG, "power-board start | ssid=%s url=%s vokie=%s:%d%s",
             CONFIG_POWER_WIFI_SSID, CONFIG_POWER_SERVICE_URL,
             CONFIG_POWER_VOKIE_HOST, CONFIG_POWER_VOKIE_PORT,
             CONFIG_POWER_VOKIE_PATH);

    // lv_init() 必须在 board_display_init() 之前：屏驱要创建 LVGL display 对象。
    lv_init();
    lv_tick_set_cb([](void) -> uint32_t {
        return (uint32_t)(esp_timer_get_time() / 1000);
    });
    board_display_init();

    power_view_build();
    board_display_backlight_set(CONFIG_POWER_BACKLIGHT);
    // 开机算「刚操作过」，否则 s_last_active_ms 还是 0，第一次循环就会立刻熄屏。
    touch_activity();

    // 电池采样任务要在建屏之后起：开机去抖约 6 秒才出第一个值，
    // 这段时间右上角显示 "--"，比显示一个猜的 100% 诚实。
    battery_init();

    power_client_start();   // 内部做 nvs_flash_init + WiFi STA + fetch 任务
    vokie_voice_start();    // I2S + 麦克风自检 + 等 WiFi 后连插件

    xTaskCreate(button_task, "power-key", 3072, NULL, 3, NULL);
    xTaskCreate(lvgl_task,   "lvgl",      8192, NULL, 4, NULL);
}
