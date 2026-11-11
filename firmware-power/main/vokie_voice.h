// Vokie 语音输入 —— 按住 BOOT 说话，松手把 PCM 推给 PC 上的 Vokie 插件。
//
// 链路
// ----
//   板子 --ws://PC:8767/vokie--> 插件 --session_start/pushAudio/session_stop--> Vokie
//
// 为什么推裸 PCM 而不是 Opus
// --------------------------
//   Opus 编码需要 esp_audio_codec（约 150 KB Flash + 初始化时约 25 KB 连续内部内存）。
//   而 16 kHz 单声道 s16le 只有 32 KB/s，局域网上完全不构成压力。
//   少一个组件、少一条内存约束、少一处失败点，换来的是插件侧一个 20 行的分支。
//
// 线程模型
// --------
//   mic_task   只做一件事：录音期间连续读 I2S 写环形缓冲。
//              必须独立成任务：i2s_channel_read 每帧阻塞 60 ms，如果和发送
//              串在一条任务里，send 的耗时会让读取逐渐落后于硬件速率，
//              最终撑爆 DMA 缓冲丢帧。
//   voice_task 连接管理 + 状态机 + 从环形缓冲取帧发送。
//
// 两个任务通过 xRingbuffer 传递，满了丢最旧（宁可少一帧，也不阻塞录音）。
#pragma once

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    VOKIE_OFF = 0,   // 没连上插件（板子会在后台每 2 s 重试）
    VOKIE_IDLE,      // 已连上，等按键
    VOKIE_REC,       // 正在录音并上传
    VOKIE_SENT,      // 刚发完，短暂提示
    VOKIE_FAIL,      // 最近一次尝试失败
} vokie_state_t;

// 建 I2S、环形缓冲与两个任务。只在 app_main 里调一次。
// 内部会先等 WiFi 拿到 IP 再开始连插件，不阻塞调用方。
void vokie_voice_start(void);

// 按下瞬间调用（早于长按判定）。true = 开始把麦克风数据灌进预滚缓冲，
// false = 停止采集。目的是让「长按」判定出来的那一刻，前面那段话已经在
// 缓冲里了 —— 否则 400 ms 的判定阈值会把第一个字吃掉。
// 必须在 set_pressed(true) 之前调 arm(true)。
void vokie_voice_arm(bool on);

// 按键状态。只写一个原子标志，可以从任意任务调用。
void vokie_voice_set_pressed(bool down);

vokie_state_t vokie_voice_state(void);

// 本次录音已持续的毫秒数（VOKIE_REC 时有效）。
int vokie_voice_rec_ms(void);

#ifdef __cplusplus
}
#endif
