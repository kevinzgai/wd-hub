// 功率屏 · LVGL 视图层（240x240）
//
// ⚠ 线程约定：本模块所有函数都必须在 LVGL 任务里调用。
//   取数任务只写 power_client 的快照，不碰控件。
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "power_client.h"
#include "battery.h"

// 建屏与全部控件。必须在 lv_init() + board_display_init() 之后调用。
void power_view_build(void);

// 用最新快照刷新。可每 200ms 调用，内部只在文字变化时重设。
// bat 传 NULL 或 bat->valid == false 时，右上角电量显示为 "--"。
void power_view_refresh(const power_data_t *d, bool wifi_ok, int64_t now_ms,
                        const battery_state_t *bat);

// BOOT 短按：完整 / 紧凑两态切换。
void power_view_toggle_compact(void);
bool power_view_is_compact(void);

// 语音浮层（覆盖整屏，不改动底层版式）。
//   kind = 0 隐藏 / 1 录音中 / 2 已发送 / 3 不可用
// 用 int 而不是直接引用 vokie_voice 的枚举，是为了让视图层不依赖语音模块。
void power_view_set_voice(int kind, int elapsed_ms);
