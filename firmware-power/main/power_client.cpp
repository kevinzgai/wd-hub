// 功率屏 · WiFi STA + HTTP 取数实现
//
// 与看板固件的 data_fetch 不同：这里没有配网、没有 NVS 服务地址、没有屏号，
// 全部从 Kconfig 读，开机就拉，拉不到就每 2 秒重试。
#include "power_client.h"

#include <string.h>
#include <stdio.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "esp_http_client.h"
#include "sdkconfig.h"

static const char *TAG = "power-net";

static power_data_t s_data;
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;
static volatile bool s_wifi_connected;

static char s_rx[4096];
static int  s_rx_len;

// ---------------------------------------------------------------- JSON 取值
// /api/power 是服务自己生成的扁平帧，字段固定、无嵌套对象、无转义字符串。
// 用 strstr 按 "key": 定位比 cJSON 省几十 KB Flash，也不用拉组件管理器依赖。
// 局限（刻意接受）：不做完整 JSON 校验；键名之间不能互为前缀带引号冒号。
static double jnum(const char *s, const char *k, double dft)
{
    char pat[32];
    snprintf(pat, sizeof pat, "\"%s\":", k);
    const char *p = strstr(s, pat);
    if (!p) return dft;
    p += strlen(pat);
    while (*p == ' ' || *p == '\t') p++;
    // null / "字符串" / [数组] 都不是数字，直接给默认值
    if (*p == 'n' || *p == '"' || *p == '[' || *p == '{') return dft;
    double v;
    return (sscanf(p, "%lf", &v) == 1) ? v : dft;
}

static void jstr(const char *s, const char *k, char *dst, size_t n)
{
    char pat[32];
    snprintf(pat, sizeof pat, "\"%s\":", k);
    const char *p = strstr(s, pat);
    p = p ? strchr(p + strlen(pat), '"') : NULL;
    if (!p) { dst[0] = '\0'; return; }
    p++;
    size_t i = 0;
    while (*p && *p != '"' && i + 1 < n) dst[i++] = *p++;
    dst[i] = '\0';
}

static int jhist(const char *s, float *out, int cap)
{
    const char *p = strstr(s, "\"hist\":[");
    if (!p) return 0;
    p += strlen("\"hist\":[");
    int n = 0;
    while (*p && *p != ']' && n < cap) {
        while (*p == ' ' || *p == ',') p++;
        if (*p == ']' || !*p) break;
        double v;
        if (sscanf(p, "%lf", &v) != 1) break;
        out[n++] = (float)v;
        while (*p && *p != ',' && *p != ']') p++;
        if (*p == ',') p++;
    }
    return n;
}

// ---------------------------------------------------------------- HTTP 收包
static esp_err_t on_http_event(esp_http_client_event_t *e)
{
    if (e->event_id == HTTP_EVENT_ON_DATA) {
        int room = (int)sizeof(s_rx) - s_rx_len - 1;
        int take = e->data_len < room ? e->data_len : room;
        if (take > 0) {
            memcpy(s_rx + s_rx_len, e->data, take);
            s_rx_len += take;
            s_rx[s_rx_len] = '\0';
        }
    }
    return ESP_OK;
}

// 返回 true = 成功解析一帧并写入快照
static bool fetch_once(void)
{
    esp_http_client_config_t cfg = {};
    cfg.url = CONFIG_POWER_SERVICE_URL;
    cfg.method = HTTP_METHOD_GET;
    cfg.timeout_ms = 3000;
    cfg.event_handler = on_http_event;
    cfg.buffer_size = 1024;

    s_rx_len = 0;
    s_rx[0] = '\0';

    esp_http_client_handle_t cli = esp_http_client_init(&cfg);
    if (!cli) return false;
    esp_err_t err = esp_http_client_perform(cli);
    int status = esp_http_client_get_status_code(cli);
    esp_http_client_cleanup(cli);

    if (err != ESP_OK || status != 200) {
        ESP_LOGW(TAG, "GET failed err=0x%x status=%d url=%s", err, status,
                 CONFIG_POWER_SERVICE_URL);
        return false;
    }

    if (s_rx[0] != '{') {
        ESP_LOGW(TAG, "bad frame (%dB): %.80s", s_rx_len, s_rx);
        return false;
    }

    power_data_t d = {};
    d.w       = (float)jnum(s_rx, "w", 0);
    d.cpu_w   = (float)jnum(s_rx, "cpu_w", 0);
    d.gpu_w   = (float)jnum(s_rx, "gpu_w", 0);
    d.max_w   = (float)jnum(s_rx, "max", 0);
    d.peak_w  = (float)jnum(s_rx, "peak", 0);
    d.cpu     = (float)jnum(s_rx, "cpu", 0);
    d.mem     = (float)jnum(s_rx, "mem", 0);
    d.mem_gb  = (float)jnum(s_rx, "mg", 0);
    d.gpu     = (float)jnum(s_rx, "gpu", 0);
    d.temp    = (float)jnum(s_rx, "temp", 0);
    d.fan     = (float)jnum(s_rx, "fan", 0);
    d.up      = (float)jnum(s_rx, "up", 0);
    d.down    = (float)jnum(s_rx, "down", 0);
    d.src     = (int)jnum(s_rx, "src", 0);
    jstr(s_rx, "ts", d.ts, sizeof(d.ts));
    d.n_hist  = jhist(s_rx, d.hist, POWER_HIST_MAX);

    d.valid = true;
    d.last_ok_ms = (int64_t)(esp_timer_get_time() / 1000);

    taskENTER_CRITICAL(&s_mux);
    d.fails = 0;
    s_data = d;
    taskEXIT_CRITICAL(&s_mux);
    return true;
}

static void mark_fail(void)
{
    taskENTER_CRITICAL(&s_mux);
    if (s_data.fails < 9999) s_data.fails++;
    taskEXIT_CRITICAL(&s_mux);
}

// ---------------------------------------------------------------- WiFi 事件
static void on_wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg; (void)data;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        s_wifi_connected = false;
        ESP_LOGW(TAG, "WiFi disconnected, will retry");
        // 不在事件回调里重连：默认事件循环任务是单线程，阻塞它会拖住 IP 事件。
        // 重连交给 fetch 任务的等待分支。
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        s_wifi_connected = true;
        ESP_LOGI(TAG, "WiFi connected");
    }
}

static void wifi_init_sta(void)
{
    esp_netif_init();
    esp_event_loop_create_default();
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t icfg = WIFI_INIT_CONFIG_DEFAULT();
    esp_wifi_init(&icfg);

    esp_event_handler_instance_t h1, h2;
    esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                        &on_wifi_event, NULL, &h1);
    esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP,
                                        &on_wifi_event, NULL, &h2);

    wifi_config_t wc = {};
    snprintf((char *)wc.sta.ssid, sizeof(wc.sta.ssid), "%s", CONFIG_POWER_WIFI_SSID);
    snprintf((char *)wc.sta.password, sizeof(wc.sta.password), "%s", CONFIG_POWER_WIFI_PASS);
    wc.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    wc.sta.sae_pwe_h2e = WPA3_SAE_PWE_BOTH;

    esp_wifi_set_mode(WIFI_MODE_STA);
    esp_wifi_set_config(WIFI_IF_STA, &wc);
    esp_wifi_start();

    ESP_LOGI(TAG, "STA ssid=%s  url=%s", CONFIG_POWER_WIFI_SSID,
             CONFIG_POWER_SERVICE_URL);
}

// ---------------------------------------------------------------- 取数任务
static void fetch_task(void *)
{
    for (;;) {
        if (!s_wifi_connected) {
            vTaskDelay(pdMS_TO_TICKS(2000));
            esp_wifi_connect();  // 已在连接中会返回错误，忽略即可
            continue;
        }
        if (!fetch_once()) mark_fail();
        vTaskDelay(pdMS_TO_TICKS(CONFIG_POWER_POLL_MS));
    }
}

// ---------------------------------------------------------------- 对外接口
void power_client_start(void)
{
    esp_err_t e = nvs_flash_init();
    if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        nvs_flash_init();
    }
    wifi_init_sta();
    xTaskCreate(fetch_task, "power-fetch", 6144, NULL, 4, NULL);
}

bool power_client_wifi_connected(void)
{
    return s_wifi_connected;
}

void power_client_copy(power_data_t *out)
{
    taskENTER_CRITICAL(&s_mux);
    *out = s_data;
    taskEXIT_CRITICAL(&s_mux);
}
