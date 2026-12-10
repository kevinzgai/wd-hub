# server/ — 主机端

跑在电脑上的部分。唯一入口是 `wb_app.py`，它同时提供两条**互不干扰**的通道：

| 通道 | 对象 | 用途 | 代码位置 |
|---|---|---|---|
| BLE | `device/`（ESP32-S3 屏幕） | 状态帧主动推送 + 按键回传（审批/作答），设备主链路 | `wb_app.py` 的 BLE 段 |
| HTTP :8080 | `client/`（Android 壳 / 浏览器 PWA） | Web 控制台 + JSON API，可选控制面 | `wb_app.py` 的 Web 段 |

**边界（重要）**：两条通道共享同一份数据源，但 HTTP **不参与设备通信**。设备永远只走 BLE，
没有 WiFi、没有 HTTP 客户端。当年那套「设备轮询 HTTP」的实现已归档在 `archive/`，
与现在的 HTTP 控制面不是一回事。

## 文件

- `wb_app.py` — 主机核心：读 WorkBuddy 本地数据、BLE 收发、Web/API、PWA 资源（内存生成）
- `wb_credential.py` — 凭据处理
- `wb_hostres.py` — 主机资源状态（不引入 psutil，避免无依赖环境启动失败）
- `API_AND_H5.md` — HTTP API 表 + 局域网 H5/PWA 使用说明
- `WorkBuddyHost.spec` / `wb_host.ico` — PyInstaller 打包配置与图标
- `start-host.bat` / `启动主机端.command` — Windows / macOS 启动脚本（自定位，与工作目录无关）
- `power/` — 电源监控服务（原 `power-service/`）

## 启动

```bash
# Windows：双击 start-host.bat，或
start-host.bat --no-restart

# macOS：必须双击 启动主机端.command（TCC 蓝牙权限要求前台 GUI 会话）

# 源码直跑（仅调试用，macOS 不要用这种方式）
py server/wb_app.py --no-daemon --web-port 8080
```

默认监听 `127.0.0.1:8080`。局域网手机访问需 `WB_HOST=0.0.0.0`，详见 `API_AND_H5.md`。

## 安全

当前 HTTP 服务**无鉴权**，仅限可信局域网使用。公网暴露前必须加 token 校验。
