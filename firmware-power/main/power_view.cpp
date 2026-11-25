// 功率屏 · LVGL 视图实现（240x240）· 暗黑复古（琥珀 CRT）
//
// 排版骨架沿用原浅色版（信息优先级不变），换的是整套视觉语言：
//   黑底 + 琥珀主色 + 直角描边 + 顶/底栏压深，模拟 80 年代单色监视器。
//   刻意不用圆角和大色块 —— 那会立刻变成"现代扁平"，复古感就没了。
//
// 右上角新增电池：GPIO17(ADC2_CH6) 读电压，GPIO38 读充电，见 battery.cpp。
//   ⚠ 电压法测电量在充电时会虚高，battery.cpp 里已按三段式处理成"真实剩余"，
//     这里只负责画，不要自己再拿 mv 算百分比。
//
// 字库实测：font_cn_72 line_height=52 / 每数字 36px；font_cn_28 line_height=35。
// 下面的 y 坐标按这两个数排，别按"72px 字体就占 72px"的直觉去改。
#include "power_view.h"

#include <stdio.h>
#include <string.h>

#include "lvgl.h"
#include "power_eyes.h"

LV_FONT_DECLARE(font_cn_12);
LV_FONT_DECLARE(font_cn_16);
LV_FONT_DECLARE(font_cn_28);
LV_FONT_DECLARE(font_cn_72);

namespace {

// ---- 暗黑复古色板 ----
constexpr uint32_t C_BG     = 0x0a0a0b;   // 屏幕黑
constexpr uint32_t C_BAR    = 0x141110;   // 顶/底栏（比底稍亮一层）
constexpr uint32_t C_INK    = 0xffb454;   // 琥珀主色
constexpr uint32_t C_ACCENT = 0xffb454;   // 进度条 / 状态点（与主色同源，语义分开）
constexpr uint32_t C_MUTED  = 0x8a7454;   // 暗琥珀（次要文字）
constexpr uint32_t C_DIM    = 0x453a2a;   // 更暗（页脚、刻度）
constexpr uint32_t C_LINE   = 0x2a2218;   // 分隔线 / 外框
constexpr uint32_t C_HOT    = 0xff5a3c;   // 高负载红
constexpr uint32_t C_TRACK  = 0x231b13;   // 进度轨道
constexpr uint32_t C_GOOD   = 0x5fd68a;   // 充电中 / 在线（复古绿）
constexpr uint32_t C_WARN   = 0xffa03c;   // 警告

constexpr int SCR_W = 240;
constexpr int PAD   = 14;
constexpr int CW    = SCR_W - PAD * 2;          // 内容宽 212
constexpr int CURVE_X = PAD, CURVE_Y = 190, CURVE_W = CW, CURVE_H = 26;
constexpr int TOP_H = 26;                       // 顶栏高度

lv_obj_t *s_scr;
lv_obj_t *s_status, *s_status_dot;
lv_obj_t *s_big, *s_dec, *s_unit, *s_peak, *s_sub;
lv_obj_t *s_lbl[3], *s_val[3], *s_track[3], *s_fill[3];
lv_obj_t *s_foot, *s_curve, *s_baseline;

// ---- 电池 ----
lv_obj_t *s_bat_body, *s_bat_tip, *s_bat_fill, *s_bat_pct;

lv_obj_t *s_mini[3];
lv_point_precise_t s_pts[POWER_HIST_MAX];

lv_obj_t *s_full_only[20];
lv_obj_t *s_mini_only[4];
int  s_full_n, s_mini_n;
bool s_compact;

// 待机态：数据控件全藏，屏上只剩顶栏（状态点 + 电量）和一对琥珀眼睛。
// 用"藏数据"而不是"盖一层全屏黑"：顶栏的状态和电量在变暗时仍然值得瞄一眼，
// 盖住等于把人最想确认的两件事藏起来。
bool s_standby;

// 眼睛的容器。单独一层，方便整块显隐；眼睛画布由 power_eyes 建在它里面。
lv_obj_t *s_eyes_box;

// 录音浮层。整屏覆盖，不参与 compact 切换 —— 录音时用户只需要看这一件事。
lv_obj_t *s_voice, *s_voice_dot, *s_voice_title, *s_voice_time, *s_voice_hint;

lv_obj_t *mk_label(lv_obj_t *p, const char *text, const lv_font_t *f, uint32_t color,
                   int x, int y, int w, lv_text_align_t align = LV_TEXT_ALIGN_LEFT)
{
    lv_obj_t *o = lv_label_create(p);
    lv_obj_set_style_text_font(o, f, 0);
    lv_obj_set_style_text_color(o, lv_color_hex(color), 0);
    lv_obj_set_style_text_align(o, align, 0);
    lv_obj_set_style_pad_all(o, 0, 0);
    lv_obj_set_pos(o, x, y);
    if (w > 0) lv_obj_set_width(o, w);   // w<=0 保持 LV_SIZE_CONTENT，用于量宽
    lv_label_set_text(o, text);
    return o;
}

lv_obj_t *mk_box(lv_obj_t *p, int x, int y, int w, int h, uint32_t color, int radius)
{
    lv_obj_t *o = lv_obj_create(p);
    lv_obj_remove_style_all(o);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_size(o, w, h);
    lv_obj_set_style_bg_color(o, lv_color_hex(color), 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(o, radius, 0);
    return o;
}

// 只有描边没有填充 —— 电池外壳、外框都用它。
lv_obj_t *mk_border(lv_obj_t *p, int x, int y, int w, int h, uint32_t color, int bw)
{
    lv_obj_t *o = lv_obj_create(p);
    lv_obj_remove_style_all(o);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_size(o, w, h);
    lv_obj_set_style_bg_opa(o, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(o, bw, 0);
    lv_obj_set_style_border_color(o, lv_color_hex(color), 0);
    return o;
}

void full_add(lv_obj_t *o) { if (s_full_n < 20) s_full_only[s_full_n++] = o; }
void mini_add(lv_obj_t *o) { if (s_mini_n < 4)  s_mini_only[s_mini_n++] = o; }

// 只有内容变了才重设文字，避免 LVGL 每 200ms 重排一遍所有标签。
void set_text(lv_obj_t *o, const char *t)
{
    const char *cur = lv_label_get_text(o);
    if (!cur || strcmp(cur, t) != 0) lv_label_set_text(o, t);
}

void apply_mode(void)
{
    // 待机态优先级最高：两组数据控件全部藏掉，只留顶栏和眼睛。
    // 这里不 return，是因为 s_standby 关掉时要靠同一条路径把版式原样还回来。
    for (int i = 0; i < s_full_n; i++) {
        lv_obj_remove_flag(s_full_only[i], LV_OBJ_FLAG_HIDDEN);
        if (s_standby || s_compact) lv_obj_add_flag(s_full_only[i], LV_OBJ_FLAG_HIDDEN);
    }
    for (int i = 0; i < s_mini_n; i++) {
        lv_obj_remove_flag(s_mini_only[i], LV_OBJ_FLAG_HIDDEN);
        if (s_standby || !s_compact) lv_obj_add_flag(s_mini_only[i], LV_OBJ_FLAG_HIDDEN);
    }
}

void paint_bar(int i, float pct, uint32_t color)
{
    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;
    int w = (int)(CW * pct / 100.0f);
    if (w < 3) w = 3;
    lv_obj_set_width(s_fill[i], w);
    lv_obj_set_style_bg_color(s_fill[i], lv_color_hex(color), 0);
}

void paint_curve(const power_data_t *d)
{
    if (d->n_hist < 2) {
        lv_obj_add_flag(s_curve, LV_OBJ_FLAG_HIDDEN);
        return;
    }
    lv_obj_remove_flag(s_curve, LV_OBJ_FLAG_HIDDEN);
    float maxv = 60.0f;
    for (int i = 0; i < d->n_hist; i++) {
        if (d->hist[i] > maxv) maxv = d->hist[i];
    }
    maxv *= 1.18f;
    for (int i = 0; i < d->n_hist; i++) {
        s_pts[i].x = (int32_t)(CURVE_W * i / (float)(d->n_hist - 1));
        float v = d->hist[i] / maxv;
        if (v > 1.0f) v = 1.0f;
        s_pts[i].y = (int32_t)(CURVE_H - 1 - (CURVE_H - 2) * v);
    }
    lv_line_set_points(s_curve, s_pts, d->n_hist);
}

// 电池：外壳 18x9，正极 2x3，内部填充按百分比伸缩（留 1px 内边距）。
// 充电时填充转绿 —— 不额外画闪电符号，240 宽下多一个图形只会挤成一团。
void paint_battery(const battery_state_t *bat)
{
    if (!bat || !bat->valid || bat->percent < 0) {
        set_text(s_bat_pct, "--");
        lv_obj_set_style_text_color(s_bat_pct, lv_color_hex(C_DIM), 0);
        lv_obj_set_width(s_bat_fill, 0);
        lv_obj_set_style_border_color(s_bat_body, lv_color_hex(C_DIM), 0);
        lv_obj_set_style_bg_color(s_bat_tip, lv_color_hex(C_DIM), 0);
        return;
    }

    int pct = bat->percent;
    if (pct > 100) pct = 100;

    char b[12];
    snprintf(b, sizeof b, "%d%%", pct);
    set_text(s_bat_pct, b);

    // 低电量用警告色，充电用绿，其余跟主色一致。
    uint32_t tone = bat->charging ? C_GOOD : (pct <= 15 ? C_HOT : (pct <= 30 ? C_WARN : C_INK));
    lv_obj_set_style_text_color(s_bat_pct, lv_color_hex(tone), 0);
    lv_obj_set_style_border_color(s_bat_body, lv_color_hex(tone), 0);
    lv_obj_set_style_bg_color(s_bat_tip, lv_color_hex(tone), 0);

    // 内部可用宽度 18 - 2(边框) - 2(左右内边距) = 14
    int w = 14 * pct / 100;
    if (pct > 0 && w < 2) w = 2;      // 有电就至少留一格，别显示成空壳
    lv_obj_set_width(s_bat_fill, w);
    lv_obj_set_style_bg_color(s_bat_fill, lv_color_hex(tone), 0);
}

}  // namespace

void power_view_build(void)
{
    s_scr = lv_obj_create(NULL);
    lv_obj_remove_style_all(s_scr);
    lv_obj_set_size(s_scr, SCR_W, SCR_W);
    lv_obj_set_style_bg_color(s_scr, lv_color_hex(C_BG), 0);
    lv_obj_set_style_bg_opa(s_scr, LV_OPA_COVER, 0);

    // ---- 复古外框：整屏 1px 描边，像一块玻璃管面板 ----
    mk_border(s_scr, 0, 0, SCR_W, SCR_W, C_LINE, 1);

    // ---- 顶栏：左状态 / 右电量 ----
    mk_box(s_scr, 1, 1, SCR_W - 2, TOP_H - 1, C_BAR, 0);

    s_status_dot = mk_box(s_scr, PAD, 10, 6, 6, C_ACCENT, 3);
    s_status = mk_label(s_scr, "连接中", &font_cn_12, C_INK, PAD + 10, 6, 130);

    s_bat_pct  = mk_label(s_scr, "--", &font_cn_12, C_DIM, 158, 6, 40, LV_TEXT_ALIGN_RIGHT);
    s_bat_body = mk_border(s_scr, 204, 8, 18, 9, C_INK, 1);
    s_bat_fill = mk_box(s_scr, 206, 10, 0, 5, C_INK, 0);
    s_bat_tip  = mk_box(s_scr, 223, 11, 2, 3, C_INK, 0);

    mk_box(s_scr, PAD, TOP_H, CW, 1, C_LINE, 0);

    // ---- 大数字（整数 72px + 小数 28px + 单位 16px）----
    s_big  = mk_label(s_scr, "0",  &font_cn_72, C_INK, PAD, 30, 0);
    s_dec  = mk_label(s_scr, ".0", &font_cn_28, C_INK, PAD + 40, 58, 44);
    s_unit = mk_label(s_scr, "W",  &font_cn_16, C_MUTED, PAD + 84, 72, 20);

    s_peak = mk_label(s_scr, "峰值 --", &font_cn_12, C_MUTED, PAD, 94, 130);
    s_sub  = mk_label(s_scr, "--",     &font_cn_12, C_DIM,
                      PAD + 130, 94, 82, LV_TEXT_ALIGN_RIGHT);

    // ---- 三条占用（完整模式）----
    // 直角条 + 暗轨道：圆角会立刻显得"现代扁平"，直角才有老式电平表的感觉。
    static const char *k_names[3] = {"CPU", "内存", "GPU"};
    for (int i = 0; i < 3; i++) {
        int ly = 112 + i * 26;
        int ty = ly + 16;
        s_lbl[i]   = mk_label(s_scr, k_names[i], &font_cn_12, C_MUTED, PAD, ly, 80);
        s_val[i]   = mk_label(s_scr, "--", &font_cn_12, C_INK,
                              PAD + 80, ly, 132, LV_TEXT_ALIGN_RIGHT);
        s_track[i] = mk_box(s_scr, PAD, ty, CW, 5, C_TRACK, 0);
        s_fill[i]  = mk_box(s_scr, PAD, ty, 3, 5, C_ACCENT, 0);
        full_add(s_lbl[i]);   full_add(s_val[i]);
        full_add(s_track[i]); full_add(s_fill[i]);
    }

    // ---- 历史曲线 ----
    s_curve = lv_line_create(s_scr);
    lv_obj_set_pos(s_curve, CURVE_X, CURVE_Y);
    lv_obj_set_size(s_curve, CURVE_W, CURVE_H);
    lv_obj_set_style_line_color(s_curve, lv_color_hex(C_INK), 0);
    lv_obj_set_style_line_width(s_curve, 2, 0);
    lv_obj_set_style_line_rounded(s_curve, false, 0);
    full_add(s_curve);
    s_baseline = mk_box(s_scr, PAD, 218, CW, 1, C_LINE, 0);
    full_add(s_baseline);

    // ---- 紧凑模式三行 ----
    s_mini[0] = mk_label(s_scr, "CPU   --", &font_cn_16, C_INK, PAD, 112, CW);
    s_mini[1] = mk_label(s_scr, "内存  --", &font_cn_16, C_INK, PAD, 144, CW);
    s_mini[2] = mk_label(s_scr, "GPU   --", &font_cn_16, C_INK, PAD, 176, CW);
    for (int i = 0; i < 3; i++) mini_add(s_mini[i]);

    // ---- 页脚（两种模式共用）----
    s_foot = mk_label(s_scr, "--", &font_cn_12, C_DIM, PAD, 222, CW);

    // ---- 待机眼睛层（在语音浮层之前建 = 语音仍然压在最上面）----
    // 容器铺满整屏但不填色：眼睛画布自己定位，顶栏在它下层仍然可见。
    s_eyes_box = lv_obj_create(s_scr);
    lv_obj_remove_style_all(s_eyes_box);
    lv_obj_set_pos(s_eyes_box, 0, 0);
    lv_obj_set_size(s_eyes_box, SCR_W, SCR_W);
    lv_obj_add_flag(s_eyes_box, LV_OBJ_FLAG_HIDDEN);

    if (!power_eyes_build(s_eyes_box)) {
        // PSRAM 分配失败：退化成一行文字，不把整机拖下水。
        mk_label(s_eyes_box, "待机", &font_cn_16, C_MUTED, 0, 112, SCR_W,
                 LV_TEXT_ALIGN_CENTER);
    }

    // ---- 语音浮层（最后创建 = 画在最上层）----
    // 深底整屏覆盖：录音时需要绝对优先的视觉反馈，压暗底下的功率信息即可，
    // 不重排任何原有控件。
    s_voice = lv_obj_create(s_scr);
    lv_obj_remove_style_all(s_voice);
    lv_obj_set_pos(s_voice, 0, 0);
    lv_obj_set_size(s_voice, SCR_W, SCR_W);
    lv_obj_set_style_bg_color(s_voice, lv_color_hex(0x050505), 0);
    lv_obj_set_style_bg_opa(s_voice, LV_OPA_90, 0);

    s_voice_dot   = mk_box(s_voice, 66, 78, 18, 18, C_HOT, 9);
    s_voice_title = mk_label(s_voice, "录音中", &font_cn_16, C_INK, 94, 78, 110);
    s_voice_time  = mk_label(s_voice, "0.0 s", &font_cn_28, C_INK, 0, 112, SCR_W,
                             LV_TEXT_ALIGN_CENTER);
    s_voice_hint  = mk_label(s_voice, "松开发送", &font_cn_12, C_MUTED, 0, 172, SCR_W,
                             LV_TEXT_ALIGN_CENTER);
    lv_obj_add_flag(s_voice, LV_OBJ_FLAG_HIDDEN);

    apply_mode();
    lv_screen_load(s_scr);
}

void power_view_refresh(const power_data_t *d, bool wifi_ok, int64_t now_ms,
                        const battery_state_t *bat)
{
    char b[80];

    bool bad = true;
    if (!wifi_ok) {
        snprintf(b, sizeof b, "连接中");
    } else if (!d->valid) {
        snprintf(b, sizeof b, "等待数据");
    } else if (d->fails > 0) {
        snprintf(b, sizeof b, "服务离线");
    } else {
        int64_t age = (now_ms - d->last_ok_ms) / 1000;
        if (age > 8) {
            snprintf(b, sizeof b, "离线 %llds", (long long)age);
        } else {
            snprintf(b, sizeof b, "在线");
            bad = false;
        }
    }
    set_text(s_status, b);
    uint32_t tone = bad ? C_WARN : C_GOOD;
    lv_obj_set_style_text_color(s_status, lv_color_hex(tone), 0);
    lv_obj_set_style_bg_color(s_status_dot, lv_color_hex(tone), 0);

    paint_battery(bat);

    float w = d->valid ? d->w : 0.0f;
    int whole = (int)w;
    int frac = (int)((w - whole) * 10.0f + 0.5f);
    if (frac >= 10) { whole += 1; frac = 0; }
    char big[16], dec[16];
    snprintf(big, sizeof big, "%d", whole);
    snprintf(dec, sizeof dec, ".%d", frac);
    set_text(s_big, big);
    set_text(s_dec, dec);

    // 功耗超过额定的八成转红 —— 复古仪表就这么表达"进红区了"。
    uint32_t main_tone = (d->max_w > 0 && w > d->max_w * 0.8f) ? C_HOT : C_INK;
    lv_obj_set_style_text_color(s_big, lv_color_hex(main_tone), 0);
    lv_obj_set_style_text_color(s_dec, lv_color_hex(main_tone), 0);

    // 小数与单位跟着整数位数走（72px 字体每数字 36px）
    lv_obj_update_layout(s_scr);
    int bw = lv_obj_get_width(s_big);
    lv_obj_set_pos(s_dec,  PAD + bw + 2,  58);
    lv_obj_set_pos(s_unit, PAD + bw + 42, 72);

    snprintf(b, sizeof b, "峰值 %.1f W", d->valid ? d->peak_w : 0.0f);
    set_text(s_peak, b);
    snprintf(b, sizeof b, "%s", d->src ? "含实测" : "整机估算");
    set_text(s_sub, b);

    paint_bar(0, d->cpu, d->cpu > 85 ? C_HOT : C_ACCENT);
    paint_bar(1, d->mem, d->mem > 90 ? C_HOT : C_ACCENT);
    paint_bar(2, d->gpu, d->gpu > 85 ? C_HOT : C_ACCENT);

    snprintf(b, sizeof b, "%.0f%%   %.1f W", d->cpu, d->cpu_w);
    set_text(s_val[0], b);
    snprintf(b, sizeof b, "%.0f%%   %.1f G", d->mem, d->mem_gb);
    set_text(s_val[1], b);
    snprintf(b, sizeof b, "%.0f%%   %.1f W", d->gpu, d->gpu_w);
    set_text(s_val[2], b);

    snprintf(b, sizeof b, "CPU   %.0f%%   %.1f W", d->cpu, d->cpu_w);
    set_text(s_mini[0], b);
    snprintf(b, sizeof b, "内存  %.0f%%   %.1f G", d->mem, d->mem_gb);
    set_text(s_mini[1], b);
    snprintf(b, sizeof b, "GPU   %.0f%%   %.1f W", d->gpu, d->gpu_w);
    set_text(s_mini[2], b);

    if (d->temp > 0) {
        snprintf(b, sizeof b, "%.0fC  ↑%.2f ↓%.2f MB/s   %s",
                 d->temp, d->up, d->down, d->ts);
    } else {
        snprintf(b, sizeof b, "↑%.2f ↓%.2f MB/s   %s", d->up, d->down, d->ts);
    }
    set_text(s_foot, b);

    paint_curve(d);
}

void power_view_toggle_compact(void)
{
    s_compact = !s_compact;
    apply_mode();
}

bool power_view_is_compact(void)
{
    return s_compact;
}

void power_view_set_standby(int stage)
{
    // stage: 0 正常 / 1 变暗 / 2 熄屏。调用方保证在 LVGL 任务里。
    static int s_last_stage = -1;
    if (stage == s_last_stage) return;
    s_last_stage = stage;
    if (!s_eyes_box) return;      // 建屏还没跑完（开机早期）

    const bool on = (stage != 0);
    if (s_standby != on) {
        s_standby = on;
        apply_mode();             // 藏 / 还数据控件
    }
    if (on) lv_obj_remove_flag(s_eyes_box, LV_OBJ_FLAG_HIDDEN);
    else    lv_obj_add_flag(s_eyes_box, LV_OBJ_FLAG_HIDDEN);

    /* 只有变暗档让眼睛跑。熄屏时背光已经是 0，动画一帧都看不见，
     * 再算就是白烧 CPU —— 这台设备省电的整套逻辑都建立在
     * "看不见的像素不算"上，这里不能破例。 */
    if (stage == 1) power_eyes_enter();
    else            power_eyes_leave();
}

void power_view_set_voice(int kind, int elapsed_ms)
{
    static int s_last_kind = -1;
    static int s_last_tenth = -1;

    // 每次刷新都重设文字会让 LVGL 每帧重排这四个控件，只在内容真的变了时动。
    if (kind == 0) {
        if (s_last_kind != 0) {
            lv_obj_add_flag(s_voice, LV_OBJ_FLAG_HIDDEN);
            s_last_kind = 0;
            s_last_tenth = -1;
        }
        return;
    }

    if (s_last_kind != kind) {
        lv_obj_remove_flag(s_voice, LV_OBJ_FLAG_HIDDEN);
        s_last_kind = kind;
        s_last_tenth = -1;

        if (kind == 1) {
            lv_obj_remove_flag(s_voice_dot, LV_OBJ_FLAG_HIDDEN);
            lv_obj_remove_flag(s_voice_time, LV_OBJ_FLAG_HIDDEN);
            lv_obj_set_pos(s_voice_dot, 66, 78);
            lv_obj_set_pos(s_voice_title, 94, 78);
            lv_obj_set_width(s_voice_title, 110);
            lv_obj_set_style_text_align(s_voice_title, LV_TEXT_ALIGN_LEFT, 0);
            lv_obj_set_style_text_color(s_voice_title, lv_color_hex(C_INK), 0);
            lv_label_set_text(s_voice_title, "录音中");
            lv_label_set_text(s_voice_hint, "松开发送");
        } else {
            // 已发送 / 不可用：没有红点，标题独占一行居中。
            lv_obj_add_flag(s_voice_dot, LV_OBJ_FLAG_HIDDEN);
            lv_obj_add_flag(s_voice_time, LV_OBJ_FLAG_HIDDEN);
            lv_obj_set_pos(s_voice_title, 0, 96);
            lv_obj_set_width(s_voice_title, SCR_W);
            lv_obj_set_style_text_align(s_voice_title, LV_TEXT_ALIGN_CENTER, 0);
            if (kind == 2) {
                lv_obj_set_style_text_color(s_voice_title, lv_color_hex(C_GOOD), 0);
                lv_label_set_text(s_voice_title, "已发送");
                lv_label_set_text(s_voice_hint, "");
            } else {
                lv_obj_set_style_text_color(s_voice_title, lv_color_hex(C_WARN), 0);
                lv_label_set_text(s_voice_title, "语音未连接");
                lv_label_set_text(s_voice_hint, "检查 Vokie 插件是否在运行");
            }
        }
    }

    if (kind == 1) {
        int tenth = elapsed_ms / 100;
        if (tenth != s_last_tenth) {
            s_last_tenth = tenth;
            char b[24];
            snprintf(b, sizeof b, "%d.%d s", elapsed_ms / 1000, (elapsed_ms % 1000) / 100);
            lv_label_set_text(s_voice_time, b);
        }
    }
}
