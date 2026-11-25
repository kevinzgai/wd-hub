// main/power_eyes.h —— 待机眼睛动画（从 firmware/main/wb_eyes.c 移植）。
//
// 造型完全沿用原版（斜睑线残月眼白 + 贴睑瞳孔 + 高光方块 + 独立眉毛），
// 只改了两处：
//   1) 配色从灰度换成琥珀单色磷光 —— 这块屏的整套 UI 是琥珀 CRT，灰色眼睛
//      贴上去会像另一台设备的画面。
//   2) 画布位置按 240x240 重新摆，眼睛略高于屏幕中线（构图习惯，不是随手放）。
//
// 用法（调用方全程待在 LVGL 任务里，本模块不自己起任务）：
//   power_eyes_build(某个 lv_obj 容器);   // 建画布 + 停着的定时器
//   power_eyes_enter();                   // 进待机态：重置 + 启动动画
//   power_eyes_leave();                   // 离开：暂停，不再算一帧
//
#pragma once

#include "lvgl.h"

#ifdef __cplusplus
extern "C" {
#endif

// 画布在父容器内的位置与尺寸（设备坐标，240x240 屏）。
// 眼睛本体 y=39..93（画布内），上下留余量给呼吸浮动。
#define POWER_EYES_X    18
#define POWER_EYES_Y    54
#define POWER_EYES_W   204
#define POWER_EYES_H    82

// 建画布。返回 false = PSRAM 分配失败，调用方应退化成纯文字待机页；
// 不能把它当致命错误 —— 为了一对眼睛把整机拖垮不值得。
//
// ⚠ 父容器被删时画布随之销毁，但缓冲和定时器还活着。所以父容器销毁前
//   **必须先调 power_eyes_free()**，否则再次 build 会因为它"看起来建过了"
//   而直接返回 true，指向一个已释放的控件。
bool power_eyes_build(lv_obj_t *parent);

// 释放画布与定时器（父容器即将被删时调用）。幂等。
void power_eyes_free(void);

// 进/出待机态。enter 会重置状态并从"闭眼"开始睁眼（像被叫醒）；
// leave 暂停定时器，此后一帧都不算。
void power_eyes_enter(void);
void power_eyes_leave(void);

// 当前是否已建好（没建好时调用 enter/leave 是安全的空操作）。
bool power_eyes_ready(void);

#ifdef __cplusplus
}
#endif
