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

// 待机态（空闲变暗 / 熄屏）。必须在 LVGL 任务里调用。
//   stage = 0 正常：数据版式，眼睛停
//   stage = 1 变暗：藏数据控件，留顶栏 + 眼睛动画
//   stage = 2 熄屏：同上但不跑动画（背光已是 0，看不见的不算）
// 重复传同一个值不会重复动作，可以每轮循环都调。
void power_view_set_standby(int stage);

// 语音浮层（覆盖整屏，不改动底层版式）。
//   kind = 0 隐藏 / 1 录音中 / 2 已发送 / 3 不可用
// 用 int 而不是直接引用 vokie_voice 的枚举，是为了让视图层不依赖语音模块。
void power_view_set_voice(int kind, int elapsed_ms);
