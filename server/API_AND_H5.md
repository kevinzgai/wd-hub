# WorkBuddy 服务端 API 与局域网 H5 使用说明

服务端 `wb_app.py` 同时承担两件事：**daemon（BLE 设备通信）** 和 **HTTP API + Web UI**。
默认监听 `0.0.0.0:8080`，同一局域网内的手机/平板可直接访问，并把页面「安装」到主屏幕全屏使用。

## 1. 启动

```bash
# 完整版（daemon + Web UI + 托盘）
py server/wb_app.py

# 只起 API/Web（不连设备，便于前端调试）
py server/wb_app.py --no-daemon --web-port 8080

# 指定监听地址 / 端口
py server/wb_app.py --web-host 0.0.0.0 --web-port 8080
```

启动日志会打印手机端地址，形如 `http://192.168.0.89:8080`。
Windows 防火墙需放行该端口（首次启动可能弹出授权）。

## 2. 局域网 H5「安装」到手机

1. 手机与电脑连**同一 WiFi**，浏览器打开 `http://<电脑局域网IP>:8080`。
2. 浏览器菜单 →「添加到主屏幕」（Chrome/Edge）或「添加到主屏幕」（Safari）。
3. 桌面出现 **WorkBuddy** 图标，点击以 standalone 全屏打开，无地址栏。

页面自带 PWA 清单、192/512 图标和 Service Worker：
- 应用外壳（HTML/图标/清单）会缓存，二次打开更快；
- `/api/*` 实时数据**不缓存**，保证状态/会话始终最新；
- 注册失败（旧浏览器或权限限制）不影响控制台正常使用。

> 注意：HTTP 局域网地址在部分浏览器上不会显示「安装」横幅，但「添加到主屏幕」手动入口始终可用。
> 若需要自动安装提示，需给地址配 HTTPS（如反代 + 自签证书）。

## 3. API 参考

所有接口返回 JSON；跨域已放开（`Access-Control-Allow-Origin: *`），便于独立 H5 前端调用。
**本服务无鉴权，仅限可信局域网使用；公网暴露前必须加 token 校验。**

### GET

| 路径 | 说明 |
|---|---|
| `/` | 控制台页面（PWA） |
| `/api/status` | 全量状态快照：设备连接、电量、会话、积分、daemon 状态等 |
| `/api/log` | 运行日志 |
| `/api/autostart` | 开机自启开关状态 `{"on": bool}` |
| `/api/device-answer` | 设备自动应答开关状态 |
| `/api/wb-live` | 活会话概览，前端判断消息可投递目标 |
| `/manifest.webmanifest` | PWA 清单 |
| `/sw.js` | Service Worker |
| `/icon-192.png` `/icon-512.png` | PWA 图标 |

### POST

| 路径 | Body | 说明 |
|---|---|---|
| `/api/login` | — | 触发登录 |
| `/api/start` | — | 启动 daemon |
| `/api/stop` | — | 停止 daemon |
| `/api/test-approval` | — | 发测试审批 |
| `/api/test-ask` | `{"multi": true}` 可选 | 发测试提问，multi=多选 |
| `/api/beep-volume` | `{"vol": 0-100, "test": 0/1}` | 设置提示音音量并下发设备 |
| `/api/test-beep` | — | 试听提示音 |
| `/api/autostart` | `{"on": true}` | 设置开机自启 |
| `/api/device-answer` | `{"on": true}` | 设置设备自动应答 |

跨域预检 `OPTIONS` 已支持（返回 204）。

### 调用示例

```bash
curl http://192.168.0.89:8080/api/status
curl -X POST http://192.168.0.89:8080/api/beep-volume \
  -H 'Content-Type: application/json' -d '{"vol":60,"test":1}'
```

## 4. 与 Android 套壳方案的关系

`client/android/` 是无地址栏的 APK 外壳，同样指向本机 `:8080`。
两者数据源相同（都是这套 API）：
- **PWA**：免安装 APK，扫码/输网址即可，适合临时设备与快速分发；
- **APK**：体验更接近原生，适合固定使用的手机。

按需要二选一或并存。
