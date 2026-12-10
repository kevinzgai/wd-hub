// 星空待机屏保：从 SPIFFS 读 stars.bin，4bit 索引解码成 RGB565 全屏背景。
//
// 设计要点：
//   · 素材在 SPIFFS（storage 分区 1MB），不进固件 → 换屏保不用重烧固件，
//     只需 esptool 写 0x620000；SPIFFS 不可用时静默降级成纯黑待机页。
//   · 只挂载 SPIFFS、不开 LVGL 文件系统：自己 fopen + 4bit 解码到 canvas，
//     避免为一张背景图打开 LV_USE_FS_* 那一整套。
//   · 帧缓冲 240x240x2 = 115KB，放 PSRAM；一片 canvas 反复更新。
#pragma once

#include "lvgl.h"
#include <stdbool.h>

#define STAR_FRAME_W      240
#define STAR_FRAME_H      240
#define STAR_FRAME_BYTES  (STAR_FRAME_W * STAR_FRAME_H / 2)  // 28800
#define STAR_PALETTE_BYTES 32
#define STAR_FRAME_COUNT   24
#define STAR_BIN_PATH      "/spiffs/stars.bin"

// 建画布并尝试挂载 SPIFFS 读素材。false = 素材不可用，待机页保持纯黑。
bool star_build(lv_obj_t *parent);

// 支持换父（与 wb_eyes 同理：两个待机页共用单例）
void star_set_parent(lv_obj_t *parent);

// 只在待机页跑动画，醒着暂停。
void star_enter(void);
void star_leave(void);

// 拆界面时释放画布（谁 build 谁 free）。
void star_free(void);

bool star_ready(void);
