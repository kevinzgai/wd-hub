// 极简 WebSocket 客户端（RFC 6455，仅 ws://，仅文本/二进制/控制帧）。
//
// 为什么不用 esp_websocket_client：
//   1. 那是个需要联网拉取的托管组件，本工程到现在为止没有任何组件依赖，
//      编译完全离线。为一条 32 KB/s 的单向音频流引入一个会自己重连、
//      自己跑任务的组件，换来的是编译链路上多一个失败点。
//   2. 我们需要的行为很少：连上、发文本、发二进制、收小文本、断开。
//      esp_websocket_client 的做法是"回调里不要阻塞"，而我们要在录音时
//      连续推送，反而要绕开它的任务模型。
//
// 不校验 Sec-WebSocket-Accept：
//   服务端（自己写的插件）不要求客户端回校验，RFC 也只要求客户端"应该"校验。
//   省掉 SHA1 实现，握手只看到 101 就认为成功。密钥仍是随机的 16 字节。
//
// 线程约定：单个 fd 只允许一条任务持有。本模块内部不加锁。
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int fd;
} ws_t;

// 建连 + 握手。成功返回 0，并把 fd 写进 out（失败时 out->fd = -1）。
// host 必须是点分 IPv4 字面量（不做 DNS，避免多一个阻塞点）。
int ws_open(ws_t *out, const char *host, uint16_t port, const char *path, int timeout_ms);

// 发一帧。opcode: 0x1=文本 0x2=二进制。返回 0 成功，-1 失败（链路已不可用）。
int ws_send(ws_t *w, uint8_t opcode, const uint8_t *data, size_t len);

// 发文本（以 NUL 结尾的 C 字符串）。
int ws_send_text(ws_t *w, const char *text);

// 收一帧。返回：
//    1  收到文本帧，内容已 NUL 结尾写入 out
//    0  超时/无数据（链路仍然可用）
//   -1  对端关闭或出错，调用方应重连
// 只关心文本；二进制、ping、pong 内部消化。
int ws_poll(ws_t *w, char *out, size_t cap, int timeout_ms);

// 关闭。可重复调用。
void ws_close(ws_t *w);

#ifdef __cplusplus
}
#endif
