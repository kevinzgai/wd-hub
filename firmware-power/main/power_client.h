// 功率屏 · 数据链路（WiFi STA + HTTP GET /api/power）
//
// 单写多读：fetch 任务写快照，LVGL 任务读。用临界区拷贝整份结构，
// 不用 mutex —— 结构只有约 240B，关中断拷一次比加锁更省事也更确定。
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define POWER_HIST_MAX 40   // 与 power-service 的 HIST_POINTS 对齐

typedef struct {
    float w, cpu_w, gpu_w, max_w, peak_w;
    float cpu, mem, gpu, mem_gb;
    float temp, fan;
    float up, down;
    int   src;                    // 1 = CPU 功率为实测（LHM WMI），0 = 估算
    char  ts[16];
    float hist[POWER_HIST_MAX];
    int   n_hist;
    bool  valid;                  // 上电后至少成功收到过一帧
    int64_t last_ok_ms;           // 上次成功时刻（单调毫秒）
    int   fails;                  // 连续失败次数
} power_data_t;

// 初始化 NVS / WiFi STA 并创建取数任务。只在 app_main 里调一次。
void power_client_start(void);

// 当前是否拿到 IP。UI 用它区分「WiFi 连不上」和「服务连不上」。
bool power_client_wifi_connected(void);

// 拷一份最新快照给 UI。
void power_client_copy(power_data_t *out);
