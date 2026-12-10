// 星空待机屏保实现。详见 star_screensaver.h。
//
// stars.bin 格式（由 tools/gen_starry_frames.py 生成）：
//   [0..31]   16 色 RGB565 调色板，小端 uint16
//   [32..]    24 帧 x 28800 字节，每帧 240x240 的 4bit 索引
//             每字节 = 高 4bit 左像素 + 低 4bit 右像素
#include "star_screensaver.h"

#include "esp_log.h"
#include "esp_spiffs.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"

#include <stdio.h>
#include <string.h>

static const char *TAG = "star-saver";

static lv_obj_t     *s_canvas   = NULL;
static uint16_t     *s_buf      = NULL;   // PSRAM, 240x240 RGB565
static uint16_t      s_pal[16];
static uint8_t      *s_frames   = NULL;   // PSRAM, 24 帧 x 28800 字节常驻
static FILE         *s_fp       = NULL;
static lv_timer_t   *s_timer    = NULL;
static uint32_t      s_frame    = 0;
static uint32_t      s_last_ms  = 0;

#define STAR_FRAME_MS  200     // 24 帧 x 200ms = 4.8s 一轮

// 从当前文件位置读一帧并解码到 s_buf。
// 文件指针会被移回帧起点，方便循环读。
static bool read_frame(uint32_t idx)
{
    if (!s_frames || idx >= STAR_FRAME_COUNT) return false;
    /* 帧数据已在 star_build 时一次性载入 PSRAM，运行时绝不碰 SPIFFS。
     * lvgl 任务栈也在 PSRAM（main.cpp），fread 触发 flash 操作会 disable
     * cache，esp_task_stack_is_sane_cache_disabled() 断言失败 → 软复位。 */
    const uint8_t *p = s_frames + (size_t)idx * STAR_FRAME_BYTES;
    uint16_t *out = s_buf;
    for (int i = 0; i < STAR_FRAME_W * STAR_FRAME_H / 2; i++) {
        uint8_t b = *p++;
        *out++ = s_pal[b >> 4];
        *out++ = s_pal[b & 0x0F];
    }
    return true;
}

static void star_tick_cb(lv_timer_t *t)
{
    (void)t;
    // 省电档位下 lv_timer 间隔会被拉长，按真实时间推进帧号（跳帧不卡时长）
    uint32_t now = (uint32_t)(esp_timer_get_time() / 1000);
    uint32_t dt  = now - s_last_ms;
    s_last_ms = now;
    uint32_t step = (dt + STAR_FRAME_MS / 2) / STAR_FRAME_MS;
    if (step == 0) step = 1;
    if (step > STAR_FRAME_COUNT) step = 1;   // 从长时间阻塞恢复，别跳整轮

    uint32_t next = (s_frame + step) % STAR_FRAME_COUNT;
    if (!read_frame(next)) return;
    s_frame = next;
    // 只改 buffer 内容，不重设 canvas（buffer 指针从 build 起就没变过）
    lv_obj_invalidate(s_canvas);
}

bool star_build(lv_obj_t *parent)
{
    if (s_canvas) {
        star_set_parent(parent);
        return true;
    }
    if (!parent) return false;

    // 挂载 SPIFFS（失败就静默降级：待机页还有眼睛+时间，不该为此崩掉）
    esp_vfs_spiffs_conf_t conf = {
        .base_path = "/spiffs",
        .partition_label = "storage",
        .max_files = 2,
        .format_if_mount_failed = false,
    };
    esp_err_t err = esp_vfs_spiffs_register(&conf);
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        ESP_LOGW(TAG, "SPIFFS 挂载失败: %s，待机页用纯黑底", esp_err_to_name(err));
        return false;
    }

    s_fp = fopen(STAR_BIN_PATH, "rb");
    if (!s_fp) {
        ESP_LOGW(TAG, "%s 不存在，待机页用纯黑底", STAR_BIN_PATH);
        return false;
    }

    uint8_t hdr[STAR_PALETTE_BYTES];
    if (fread(hdr, 1, sizeof(hdr), s_fp) != sizeof(hdr)) {
        ESP_LOGW(TAG, "stars.bin 头部不完整");
        fclose(s_fp); s_fp = NULL;
        return false;
    }
    for (int i = 0; i < 16; i++) {
        s_pal[i] = (uint16_t)(hdr[i * 2] | (hdr[i * 2 + 1] << 8));
    }

    // 快速校验：文件大小应该恰好 = 32 + 24*28800
    fseek(s_fp, 0, SEEK_END);
    long size = ftell(s_fp);
    if (size != STAR_PALETTE_BYTES + (long)STAR_FRAME_COUNT * STAR_FRAME_BYTES) {
        ESP_LOGW(TAG, "stars.bin 大小 %ld 不符，待机页用纯黑底", size);
        fclose(s_fp); s_fp = NULL;
        return false;
    }

    /* 一次性把 24 帧读进 PSRAM 常驻，之后关掉文件。
     * 关键：lvgl 任务栈在 PSRAM，运行期 fread(SPIFFS) 会 disable cache 并
     * 触发 esp_task_stack_is_sane_cache_disabled() 断言，直接软复位 ——
     * 实测每次进待机 0.1s 就崩。675KB PSRAM 换稳定，值得。 */
    const size_t frames_bytes = (size_t)STAR_FRAME_COUNT * STAR_FRAME_BYTES;
    s_frames = (uint8_t *)heap_caps_malloc(frames_bytes, MALLOC_CAP_SPIRAM);
    if (!s_frames) {
        ESP_LOGE(TAG, "星空帧数据分配失败（%u KB PSRAM）",
                 (unsigned)(frames_bytes / 1024));
        fclose(s_fp); s_fp = NULL;
        return false;
    }
    if (fseek(s_fp, STAR_PALETTE_BYTES, SEEK_SET) != 0 ||
        fread(s_frames, 1, frames_bytes, s_fp) != frames_bytes) {
        ESP_LOGW(TAG, "stars.bin 帧数据读取失败，待机页用纯黑底");
        heap_caps_free(s_frames); s_frames = NULL;
        fclose(s_fp); s_fp = NULL;
        return false;
    }
    fclose(s_fp);
    s_fp = NULL;

    s_buf = (uint16_t *)heap_caps_malloc(STAR_FRAME_W * STAR_FRAME_H * 2, MALLOC_CAP_SPIRAM);
    if (!s_buf) {
        ESP_LOGE(TAG, "星空帧缓冲分配失败（115KB PSRAM）");
        fclose(s_fp); s_fp = NULL;
        return false;
    }
    memset(s_buf, 0, STAR_FRAME_W * STAR_FRAME_H * 2);

    s_canvas = lv_canvas_create(parent);
    lv_canvas_set_buffer(s_canvas, s_buf, STAR_FRAME_W, STAR_FRAME_H, LV_COLOR_FORMAT_RGB565);
    lv_obj_set_pos(s_canvas, 0, 0);
    lv_obj_set_size(s_canvas, STAR_FRAME_W, STAR_FRAME_H);
    lv_obj_move_background(s_canvas);   // 眼睛和时间浮在星空之上

    s_timer = lv_timer_create(star_tick_cb, STAR_FRAME_MS, NULL);
    if (s_timer) lv_timer_pause(s_timer);

    s_frame = 0;
    s_last_ms = (uint32_t)(esp_timer_get_time() / 1000);
    read_frame(0);
    lv_obj_invalidate(s_canvas);

    ESP_LOGI(TAG, "星空屏保就绪: %d 帧 x %dx%d, 4bit->RGB565, %.1fs 一轮",
             STAR_FRAME_COUNT, STAR_FRAME_W, STAR_FRAME_H,
             STAR_FRAME_COUNT * STAR_FRAME_MS / 1000.0f);
    return true;
}

void star_set_parent(lv_obj_t *parent)
{
    if (!s_canvas || !parent) return;
    if (lv_obj_get_parent(s_canvas) == parent) return;
    lv_obj_set_parent(s_canvas, parent);
    lv_obj_set_pos(s_canvas, 0, 0);
    lv_obj_move_background(s_canvas);
}

void star_enter(void)
{
    if (!s_timer) return;
    s_frame = 0;
    s_last_ms = (uint32_t)(esp_timer_get_time() / 1000);
    read_frame(0);
    lv_obj_invalidate(s_canvas);
    lv_timer_resume(s_timer);
}

void star_leave(void)
{
    if (s_timer) lv_timer_pause(s_timer);
}

void star_free(void)
{
    if (s_timer) { lv_timer_delete(s_timer); s_timer = NULL; }
    if (s_canvas) { lv_obj_delete(s_canvas); s_canvas = NULL; }
    if (s_fp) { fclose(s_fp); s_fp = NULL; }
    if (s_frames) { heap_caps_free(s_frames); s_frames = NULL; }
    if (s_buf) { heap_caps_free(s_buf); s_buf = NULL; }
}

bool star_ready(void) { return s_timer != NULL; }
