#include "vokie_voice.h"

#include <atomic>
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/ringbuf.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "driver/i2s_std.h"
#include "sdkconfig.h"

#include "board_config.h"
#include "power_client.h"
#include "ws_client.h"

static const char *TAG = "vokie";

namespace {

constexpr int kSampleRate   = 16000;
constexpr int kFrameSamples = 960;                  // 60 ms
constexpr int kFrameBytes   = kFrameSamples * 2;    // 1920 B
constexpr int kBytesPerMs   = kSampleRate * 2 / 1000;  // 32 B/ms

constexpr int kReconnectMs  = 2000;
constexpr int kSentHoldMs   = 1200;     // 「已发送」浮层停留时长，太短会看不见
// 16 KB ≈ 512 ms：既是预滚窗口，也是发送侧的抗抖动余量。
// 长按判定阈值 400 ms，预滚期间的音频必须完整装得下，否则会吃掉字头。
constexpr size_t kRingBytes = 16 * 1024;

ws_t  s_ws = {-1};
i2s_chan_handle_t s_rx = nullptr;
RingbufHandle_t   s_rb = nullptr;

std::atomic<bool> s_arm{false};       // 按下即开始采集（预滚），不等长按判定
std::atomic<bool> s_pressed{false};   // 长按成立，正式录音并上传
std::atomic<bool> s_capture{false};
std::atomic<int>  s_state{VOKIE_OFF};
std::atomic<int>  s_rec_ms{0};

// ---------------------------------------------------------------- 工具

void apply_gain(int16_t *p, size_t samples)
{
    const int g = CONFIG_POWER_MIC_GAIN;
    if (g == 100) return;
    for (size_t i = 0; i < samples; i++) {
        int32_t s = (int32_t)p[i] * g / 100;
        if (s > 32767) s = 32767;
        if (s < -32768) s = -32768;
        p[i] = (int16_t)s;
    }
}

void drop_pending(void)
{
    size_t n = 0;
    for (;;) {
        void *p = xRingbufferReceiveUpTo(s_rb, &n, 0, kFrameBytes);
        if (!p) break;
        vRingbufferReturnItem(s_rb, p);
    }
}

// 写入最新一帧；满了先丢最旧的一块再写。
// 预滚阶段没人消费缓冲，如果只写不清就会一直丢新数据，留下的全是按下
// 最初那段静音 —— 正好和「保住字头」的目标相反。
bool push_latest(const int16_t *src, size_t bytes)
{
    if (xRingbufferSend(s_rb, src, bytes, 0) == pdTRUE) return true;
    size_t n = 0;
    void *p = xRingbufferReceiveUpTo(s_rb, &n, 0, bytes);
    if (p) vRingbufferReturnItem(s_rb, p);
    return xRingbufferSend(s_rb, src, bytes, 0) == pdTRUE;
}

// ---------------------------------------------------------------- I2S

bool mic_init(void)
{
    i2s_chan_config_t ch = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_1, I2S_ROLE_MASTER);
    ch.dma_desc_num  = 6;
    ch.dma_frame_num = 320;          // 6 × 320 / 16000 ≈ 120 ms 硬件缓冲
    ch.auto_clear    = true;
    esp_err_t err = i2s_new_channel(&ch, nullptr, &s_rx);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "i2s_new_channel 失败: %s", esp_err_to_name(err));
        return false;
    }

    i2s_std_config_t cfg = {};
    cfg.clk_cfg  = I2S_STD_CLK_DEFAULT_CONFIG(kSampleRate);
    // 实测（真机 PCM 落盘分析，两轮）：
    //   1) 配 16bit slot 时，相邻两个采样 100% 完全相同 —— 说明麦克风内部按
    //      BCLK/64 恢复采样时钟，而主机按 BCLK/32 组帧，等于主机每两帧才拿到
    //      一个新样本，有效采样率只有 8 kHz，时间轴和音调都错。
    //   2) 右声道是恒定直流，只有左声道有音频。
    // 所以这里按 32bit slot（BCLK = 64 × fs）收发，读取后取左声道、右移 16 位还原。
    cfg.slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT,
                                                       I2S_SLOT_MODE_STEREO);
    cfg.slot_cfg.slot_bit_width = I2S_SLOT_BIT_WIDTH_32BIT;
    cfg.gpio_cfg.mclk = I2S_GPIO_UNUSED;
    cfg.gpio_cfg.bclk = BOARD_MIC_SCK;
    cfg.gpio_cfg.ws   = BOARD_MIC_WS;
    cfg.gpio_cfg.dout = I2S_GPIO_UNUSED;
    cfg.gpio_cfg.din  = BOARD_MIC_DIN;

    err = i2s_channel_init_std_mode(s_rx, &cfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "i2s_channel_init_std_mode 失败: %s", esp_err_to_name(err));
        return false;
    }
    err = i2s_channel_enable(s_rx);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "i2s_channel_enable 失败: %s", esp_err_to_name(err));
        return false;
    }
    ESP_LOGI(TAG, "I2S RX 就绪 ws=%d bclk=%d din=%d @ %d Hz",
             (int)BOARD_MIC_WS, (int)BOARD_MIC_SCK, (int)BOARD_MIC_DIN, kSampleRate);
    return true;
}

// 上电自检：读 300 ms 算 RMS 与峰值。
// 这块板子的麦克风从来没有被这套固件采集过，所以第一次必须留下可核对的数据 ——
// 峰值接近 0 说明引脚不对或 mic 没供电，别去猜。
void mic_selftest(void)
{
    int32_t buf[320];
    size_t got = 0;
    int64_t sum = 0;
    int n = 0;
    int peak = 0;

    for (int i = 0; i < 15; i++) {
        if (i2s_channel_read(s_rx, buf, sizeof buf, &got, pdMS_TO_TICKS(50)) != ESP_OK) break;
        // 只统计左声道（偶索引），右声道是恒定直流；>>16 还原成 int16 量级。
        const size_t samples = got / 4;
        for (size_t k = 0; k + 1 < samples; k += 2) {
            int v = (int)(buf[k] >> 16);
            sum += (int32_t)v * v;
            int a = (v < 0) ? -v : v;
            if (a > peak) peak = a;
            n++;
        }
    }
    if (n == 0) {
        ESP_LOGW(TAG, "麦克风自检: 读不到任何样本");
        return;
    }
    int rms = (int)sqrtf((float)sum / (float)n);
    ESP_LOGI(TAG, "麦克风自检: %d 采样 RMS=%d 峰值=%d %s",
             n, rms, peak, peak > 40 ? "(有信号)" : "(疑似静音，检查 MIC 引脚)");
}

// ---------------------------------------------------------------- 任务

void mic_task(void *)
{
    static int32_t raw[kFrameSamples * 2];   // 32bit slot：L/R 交错
    static int16_t mono[kFrameSamples];
    for (;;) {
        // 按下即采集（预滚）：长按成立时，前面 400 ms 的话已经在缓冲里。
        if (!s_arm.load()) {
            vTaskDelay(pdMS_TO_TICKS(20));
            continue;
        }
        size_t got = 0;
        esp_err_t err = i2s_channel_read(s_rx, raw, sizeof raw, &got, pdMS_TO_TICKS(200));
        if (err == ESP_OK && got >= 8) {
            // 每 8 字节一个 stereo 帧（L + R，各 32bit），只保留左声道，
            // 右移 16 位把 32bit slot 里的有效音频还原成 int16。
            const size_t frames = got / 8;
            for (size_t i = 0; i < frames; i++) mono[i] = (int16_t)(raw[i * 2] >> 16);
            push_latest(mono, frames * 2);
        }
    }
}

bool wait_ready(void)
{
    char rx[256];
    int64_t t0 = esp_timer_get_time() / 1000;
    while (esp_timer_get_time() / 1000 - t0 < 2000) {
        int r = ws_poll(&s_ws, rx, sizeof rx, 200);
        if (r < 0) return false;
        if (r > 0 && strstr(rx, "\"ready\"")) return true;
    }
    ESP_LOGW(TAG, "插件未回 ready");
    return false;
}

// 一次完整连接周期。返回 false 表示链路断了，调用方负责退避重连。
bool session_loop(void)
{
    if (ws_open(&s_ws, CONFIG_POWER_VOKIE_HOST, (uint16_t)CONFIG_POWER_VOKIE_PORT,
                CONFIG_POWER_VOKIE_PATH, 3000) != 0) {
        return false;
    }

    char hello[192];
    snprintf(hello, sizeof hello,
             "{\"type\":\"hello\",\"name\":\"xiaozhi-led\",\"codec\":\"pcm16\","
             "\"rate\":%d,\"ch\":1,\"frame_ms\":60,\"gain\":%d}",
             kSampleRate, CONFIG_POWER_MIC_GAIN);
    if (ws_send_text(&s_ws, hello) != 0 || !wait_ready()) {
        ws_close(&s_ws);
        return false;
    }

    s_state = VOKIE_IDLE;
    ESP_LOGI(TAG, "就绪，按住 BOOT 说话");

    char rx[256];
    for (;;) {
        const bool down = s_pressed.load();
        const vokie_state_t st = (vokie_state_t)s_state.load();

        if (down && st != VOKIE_REC) {
            if (ws_send_text(&s_ws, "{\"type\":\"start\"}") != 0) return false;
            // 注意：这里刻意不清空缓冲。里面是按键按下（arm）之后累积的预滚音频，
            // 正是长按判定那 400 ms 里说的话，清掉就等于吃掉第一个字。
            const size_t prefill = kRingBytes - xRingbufferGetCurFreeSize(s_rb);
            s_rec_ms = 0;
            s_capture = true;
            s_state = VOKIE_REC;
            ESP_LOGI(TAG, "开始录音（含 %u B 预滚 ≈ %u ms）",
                     (unsigned)prefill, (unsigned)(prefill / kBytesPerMs));
            continue;
        }

        if (!down && st == VOKIE_REC) {
            s_capture = false;
            // 缓冲里剩下的还没发完，先送出去再收尾（最多一帧，几十毫秒）。
            size_t n = 0;
            void *p;
            while ((p = xRingbufferReceiveUpTo(s_rb, &n, 0, kFrameBytes)) != nullptr) {
                ws_send(&s_ws, 0x2, (const uint8_t *)p, n);
                vRingbufferReturnItem(s_rb, p);
            }
            if (ws_send_text(&s_ws, "{\"type\":\"stop\"}") != 0) return false;
            ESP_LOGI(TAG, "录音结束 %d ms", s_rec_ms.load());
            s_state = VOKIE_SENT;
            vTaskDelay(pdMS_TO_TICKS(kSentHoldMs));
            s_state = VOKIE_IDLE;
            continue;
        }

        if (s_state.load() == VOKIE_REC) {
            size_t n = 0;
            void *p = xRingbufferReceiveUpTo(s_rb, &n, pdMS_TO_TICKS(20), kFrameBytes);
            if (p && n) {
                apply_gain((int16_t *)p, n / 2);
                int rc = ws_send(&s_ws, 0x2, (const uint8_t *)p, n);
                vRingbufferReturnItem(s_rb, p);
                if (rc != 0) return false;
                s_rec_ms = s_rec_ms.load() + (int)(n / kBytesPerMs);
            }
        } else {
            // 空闲：靠服务端心跳/关闭感知断链。
            int r = ws_poll(&s_ws, rx, sizeof rx, 50);
            if (r < 0) return false;
        }
    }
}

void voice_task(void *)
{
    // 先等 IP，再开始连插件。连不上就一直退避重试，不影响功率屏。
    while (!power_client_wifi_connected()) {
        vTaskDelay(pdMS_TO_TICKS(500));
    }

    for (;;) {
        if (!session_loop()) {
            ws_close(&s_ws);
            s_capture = false;
            s_state = VOKIE_OFF;
            vTaskDelay(pdMS_TO_TICKS(kReconnectMs));
        }
    }
}

}  // namespace

extern "C" void vokie_voice_start(void)
{
    if (!mic_init()) {
        s_state = VOKIE_FAIL;
        return;
    }
    mic_selftest();

    s_rb = xRingbufferCreate(kRingBytes, RINGBUF_TYPE_BYTEBUF);
    if (!s_rb) {
        ESP_LOGE(TAG, "环形缓冲创建失败，语音功能不可用");
        s_state = VOKIE_FAIL;
        return;
    }

    // mic 任务栈很小（只有一段 i2s 调用），voice 任务要容纳 hello/帧缓冲。
    xTaskCreate(mic_task,   "vokie-mic", 4096, nullptr, 6, nullptr);
    xTaskCreate(voice_task, "vokie-net", 7168, nullptr, 5, nullptr);
}

extern "C" void vokie_voice_arm(bool on)
{
    if (!on) {
        s_arm = false;
        return;
    }
    // 只在「未 arm → arm」这一下降沿清缓冲：清掉上一轮残留，
    // 从干净状态开始预滚。已经在 arm 状态就别清，否则每 20 ms 清一次。
    if (!s_arm.exchange(true)) drop_pending();
}

extern "C" void vokie_voice_set_pressed(bool down)
{
    s_pressed = down;
}

extern "C" vokie_state_t vokie_voice_state(void)
{
    return (vokie_state_t)s_state.load();
}

extern "C" int vokie_voice_rec_ms(void)
{
    return s_rec_ms.load();
}
