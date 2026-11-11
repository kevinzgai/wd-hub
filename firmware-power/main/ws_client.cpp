#include "ws_client.h"

#include <stdio.h>
#include <string.h>

#include "lwip/sockets.h"
#include "esp_random.h"
#include "esp_log.h"

static const char *TAG = "ws";

// ---------------------------------------------------------------- base64
// 只做 encode：握手只需要把 16 字节随机数编成 Sec-WebSocket-Key。
// 为了这一件事引入 mbedtls 的 base64 + sha1 不划算（见头文件里的说明）。
static int b64_encode(const uint8_t *src, int n, char *dst)
{
    static const char T[] =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    int o = 0;
    for (int i = 0; i < n; i += 3) {
        int v = src[i] << 16;
        if (i + 1 < n) v |= src[i + 1] << 8;
        if (i + 2 < n) v |= src[i + 2];
        dst[o++] = T[(v >> 18) & 63];
        dst[o++] = T[(v >> 12) & 63];
        dst[o++] = (i + 1 < n) ? T[(v >> 6) & 63] : '=';
        dst[o++] = (i + 2 < n) ? T[v & 63] : '=';
    }
    dst[o] = '\0';
    return o;
}

static int send_all(int fd, const uint8_t *p, size_t n)
{
    while (n > 0) {
        int r = send(fd, p, n, 0);
        if (r <= 0) return -1;
        p += r;
        n -= (size_t)r;
    }
    return 0;
}

static int recv_exact(int fd, uint8_t *p, size_t n)
{
    while (n > 0) {
        int r = recv(fd, p, n, 0);
        if (r <= 0) return -1;
        p += r;
        n -= (size_t)r;
    }
    return 0;
}

int ws_open(ws_t *out, const char *host, uint16_t port, const char *path, int timeout_ms)
{
    if (!out) return -1;
    out->fd = -1;
    if (!host || !*host) return -1;

    int fd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (fd < 0) {
        ESP_LOGW(TAG, "socket() 失败");
        return -1;
    }

    struct timeval tv;
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);

    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons(port);
    if (inet_pton(AF_INET, host, &sa.sin_addr) != 1) {
        ESP_LOGW(TAG, "地址非法: %s", host);
        close(fd);
        return -1;
    }
    if (connect(fd, (struct sockaddr *)&sa, sizeof sa) != 0) {
        close(fd);
        return -1;   // 上层会周期性重试，这里不打日志免得刷屏
    }

    uint8_t key[16];
    esp_fill_random(key, sizeof key);
    char k64[32];
    b64_encode(key, (int)sizeof key, k64);

    char req[288];
    int n = snprintf(req, sizeof req,
                     "GET %s HTTP/1.1\r\n"
                     "Host: %s:%u\r\n"
                     "Upgrade: websocket\r\n"
                     "Connection: Upgrade\r\n"
                     "Sec-WebSocket-Key: %s\r\n"
                     "Sec-WebSocket-Version: 13\r\n"
                     "\r\n",
                     path, host, (unsigned)port, k64);
    if (n <= 0 || n >= (int)sizeof req || send_all(fd, (const uint8_t *)req, (size_t)n) != 0) {
        close(fd);
        return -1;
    }

    char resp[384];
    int got = 0;
    resp[0] = '\0';
    while (got < (int)sizeof resp - 1) {
        int r = recv(fd, resp + got, sizeof resp - 1 - (size_t)got, 0);
        if (r <= 0) {
            ESP_LOGW(TAG, "握手无响应 (%d)", r);
            close(fd);
            return -1;
        }
        got += r;
        resp[got] = '\0';
        if (strstr(resp, "\r\n\r\n")) break;
    }
    if (strncmp(resp, "HTTP/1.1 101", 12) != 0) {
        ESP_LOGW(TAG, "握手被拒: %.40s", resp);
        close(fd);
        return -1;
    }

    out->fd = fd;
    ESP_LOGI(TAG, "已连接 ws://%s:%u%s", host, (unsigned)port, path);
    return 0;
}

int ws_send(ws_t *w, uint8_t opcode, const uint8_t *data, size_t len)
{
    if (!w || w->fd < 0) return -1;

    uint8_t hdr[14];
    size_t hl = 0;
    hdr[hl++] = (uint8_t)(0x80 | (opcode & 0x0f));
    if (len < 126) {
        hdr[hl++] = (uint8_t)(0x80 | len);
    } else if (len < 65536) {
        hdr[hl++] = 0x80 | 126;
        hdr[hl++] = (uint8_t)(len >> 8);
        hdr[hl++] = (uint8_t)(len & 0xff);
    } else {
        hdr[hl++] = 0x80 | 127;
        for (int i = 7; i >= 0; i--) hdr[hl++] = (uint8_t)((uint64_t)len >> (i * 8));
    }
    uint8_t mask[4];
    esp_fill_random(mask, 4);
    memcpy(hdr + hl, mask, 4);
    hl += 4;

    if (send_all(w->fd, hdr, hl) != 0) {
        w->fd = -1;
        return -1;
    }

    // 分块掩码，避免为大帧在栈上开整份副本（音频帧 1920B，块 512B 足够）。
    uint8_t tmp[512];
    size_t off = 0;
    while (off < len) {
        size_t c = len - off;
        if (c > sizeof tmp) c = sizeof tmp;
        for (size_t i = 0; i < c; i++) tmp[i] = data[off + i] ^ mask[(off + i) & 3];
        if (send_all(w->fd, tmp, c) != 0) {
            w->fd = -1;
            return -1;
        }
        off += c;
    }
    return 0;
}

int ws_send_text(ws_t *w, const char *text)
{
    if (!text) return -1;
    return ws_send(w, 0x1, (const uint8_t *)text, strlen(text));
}

int ws_poll(ws_t *w, char *out, size_t cap, int timeout_ms)
{
    if (!w || w->fd < 0 || !out || cap < 2) return -1;

    fd_set rs;
    FD_ZERO(&rs);
    FD_SET((unsigned)w->fd, &rs);
    struct timeval tv;
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;

    int s = select(w->fd + 1, &rs, NULL, NULL, &tv);
    if (s == 0) return 0;
    if (s < 0) {
        w->fd = -1;
        return -1;
    }

    uint8_t h[2];
    if (recv_exact(w->fd, h, 2) != 0) {
        w->fd = -1;
        return -1;
    }
    uint8_t op = (uint8_t)(h[0] & 0x0f);
    bool masked = (h[1] & 0x80) != 0;
    uint64_t len = (uint64_t)(h[1] & 0x7f);

    if (len == 126) {
        uint8_t e[2];
        if (recv_exact(w->fd, e, 2) != 0) { w->fd = -1; return -1; }
        len = ((uint64_t)e[0] << 8) | e[1];
    } else if (len == 127) {
        uint8_t e[8];
        if (recv_exact(w->fd, e, 8) != 0) { w->fd = -1; return -1; }
        len = 0;
        for (int i = 0; i < 8; i++) len = (len << 8) | e[i];
    }
    uint8_t mask[4] = {0, 0, 0, 0};
    if (masked && recv_exact(w->fd, mask, 4) != 0) { w->fd = -1; return -1; }

    if (op == 0x8) {   // close
        w->fd = -1;
        return -1;
    }

    // 超长帧必须整份读完，否则后面的帧会错位。保留前 cap-1 字节，其余丢弃。
    size_t keep = (len < (uint64_t)cap - 1) ? (size_t)len : cap - 1;
    if (keep && recv_exact(w->fd, (uint8_t *)out, keep) != 0) { w->fd = -1; return -1; }
    if (masked) {
        for (size_t i = 0; i < keep; i++) out[i] = (char)(out[i] ^ (char)mask[i & 3]);
    }
    out[keep] = '\0';

    uint64_t left = len - keep;
    uint8_t junk[64];
    while (left > 0) {
        size_t c = (left > sizeof junk) ? sizeof junk : (size_t)left;
        if (recv_exact(w->fd, junk, c) != 0) { w->fd = -1; return -1; }
        left -= c;
    }

    return (op == 0x1) ? 1 : 0;
}

void ws_close(ws_t *w)
{
    if (!w || w->fd < 0) return;
    // 礼貌关闭：发一个 close 帧后立刻关 socket。发不出去也不影响。
    uint8_t hdr[6];
    hdr[0] = 0x88;
    hdr[1] = 0x80;
    uint8_t mask[4];
    esp_fill_random(mask, 4);
    memcpy(hdr + 2, mask, 4);
    (void)send_all(w->fd, hdr, sizeof hdr);
    shutdown(w->fd, SHUT_RDWR);
    close(w->fd);
    w->fd = -1;
}
