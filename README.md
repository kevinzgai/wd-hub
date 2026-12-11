# WorkBuddy 看板 · xiaozhiLed

把 WorkBuddy 的工作状态投到两块屏上：一块 1.54 寸 ESP32-S3 小屏（抬头就看），一块手机横向大屏（坐在电脑前用）。

A real-time WorkBuddy status board: an ESP32-S3 panel over BLE, plus a phone second screen over LAN HTTP/SSE.

## 截图速览

以下均为实拍 / 真机截图。原图在 `scripts/screenshots/`（不入库），精选副本放在 `docs/images/`。

### 硬件与设备屏

<p align="center">
  <img src="docs/images/device-overview.jpg" width="300" alt="硬件实拍">
  <img src="docs/images/device-screen.png" width="200" alt="ESP32 设备屏">
</p>
<p align="center"><sub>左：1.54 寸 ESP32-S3 硬件　·　右：设备屏今日消耗页</sub></p>

### Web 控制台（手机浏览器）

<p align="center">
  <img src="docs/images/web-console.png" width="260" alt="Web 控制台">
</p>
<p align="center"><sub>设备状态、提示音、积分、ACP 会话等共用同一份数据源</sub></p>

### 手机第二屏

<p align="center">
  <img src="docs/images/phone-landscape.png" width="420" alt="横屏三列">
  <img src="docs/images/phone-ask.png" width="420" alt="提问弹窗">
</p>
<p align="center"><sub>左：横屏三列常显　·　右：提问弹窗（选项回显）</sub></p>

<p align="center">
  <img src="docs/images/phone-approval.png" width="420" alt="审批弹窗">
  <img src="docs/images/phone-portrait.png" width="190" alt="竖屏单列">
</p>
<p align="center"><sub>左：审批弹窗　·　右：竖屏自适应单列</sub></p>

## 1. 项目结构速览

| 目录 | 作用 |
|---|---|
| `server/` | **主机端**：`wb_app.py` 读 WorkBuddy 本地数据、BLE 收发、HTTP API + Web UI、手机第二屏 SSE；`power/` 电源监控 |
| `device/` | **ESP32-S3 固件**：ESP-IDF + LVGL，按键、显示、I2S 音频、BLE 协议栈 |
| `client/` | **Android 壳**：WebView 配置页 + 网络第二屏入口（`DeviceActivity`） |
| `tests/` | 回归测试，`./tests/run_all.sh` |
| `tools/` | 字库、提示音、图标生成脚本与排查工具 |
| `docs/` | 需求文档、图片、`ui-design/`（第二屏设计稿） |
| `scripts/` | 自检/截图/串口辅助；`scripts/screenshots/` 只在本机保存，不入库 |
| `archive/` | 已废弃的 WiFi/HTTP 老架构与一次性脚本 |
| `audio/`、`reference/`、`toolchain/`、`video/`、`wd-hub-design/` | 素材、参考资料、本地工具链与预览 |

## 2. 架构与通道

主机端 `server/wb_app.py` 是唯一数据源：读 `~/.workbuddy`，再把帧主动推出去。

```text
                              ┌─ BLE notify/write ──► device/  ESP32-S3 (240×240)
WorkBuddy 本机数据 ──► server/wb_app.py ─┤                         ◄─ 按键/作答回传
   (~/.workbuddy)            (主机端)    │
                              ├─ HTTP/SSE ──────────► /device-screen  手机第二屏
                              │                       ◄─ POST /api/phone/uplink
                              └─ HTTP :8080 ────────► / 与 /api/*  Web 控制台 / PWA
```

| 通道 | 对象 | 下行 | 上行 | 说明 |
|---|---|---|---|---|
| BLE | ESP32-S3 屏 | `status_list` / `credit` / `usage` / `ask` / `approval` / `cfg` | `key` / `ask_answer` / `battery` / `ack` | 设备主链路，固件不变 |
| HTTP/SSE | 手机第二屏 | `GET /api/phone/stream` | `POST /api/phone/uplink` | 手机当第二块屏，按键与设备等价 |
| HTTP | 浏览器控制台 | `GET /` + `/api/*` | `POST /api/*` | 看日志、推测试帧、改音量 |

三条设计约束：

- **帧由主机端主动推，设备不拉取。** ESP32-S3 没有 WiFi/HTTP 客户端，唯一上行是 BLE 回传按键。
- **设备端一帧一屏，内容全在主机端。** 改设备屏显示只改主机下发逻辑；手机第二屏是独立 H5，可一次显示多个面板。
- **能力位协商（caps）。** 设备 hello 声明支持哪些帧（审批 / 提问 / 多选），老固件不会被新帧卡死。

### 为什么设备走 BLE、手机走 HTTP

- 2026-10-31 前设备走 `WiFi → 本机 :27777 → 轮询`。配网、换网、IP 漂移的维护成本超过一块状态屏的价值，已整体归档到 `archive/`。
- 设备改 BLE 后不需要配网，交互延迟从秒级降到百毫秒级。
- 手机第二屏最初也试过 BLE GATT，但 Windows WinRT 蓝牙栈连接 Android 随机地址设备极不稳定（`get_gatt_services_async` 超时、经典蓝牙/BLE 节点抢连）。手机端改用 HTTP/SSE 后完全绕开 Windows 蓝牙栈，浏览器直接打开即可。
- 两种 HTTP 不是一回事：老架构是**设备轮询 HTTP**，现在 HTTP 只服务**浏览器与手机第二屏**，设备侧永远只走 BLE。

## 3. 屏幕上有什么

### 3.1 ESP32-S3（240×240）

**4 个导航页**短按循环、长按返回：

| 页 | 内容 |
|---|---|
| 配额总览 | 剩余配额 / 已用 / 今日消耗 + 环形进度 |
| 会话列表 | 活跃会话卡（状态、项目、当前动作、token） |
| 运行详情 | 会话模型 / 时长 / 阶段 / 进度 |
| 今日消耗 | 总量 / 请求数 / 缓存命中 / 模型分布 |

**3 个事件页**由主机帧自动弹出，优先级高于导航页：

| 页 | 触发 | 操作 |
|---|---|---|
| 命令审批 | `approval` | 短按允许，长按拒绝 |
| 请选择 | `ask` | 短按切下一个选项，长按提交；单键板不支持多选 |
| 待机（大眼睛） | 本地空闲 10 分钟且无人干活；再 60 分钟进休眠（背光 5%，眼睛仍在） | 任意键唤醒 |

提示音五段语义（DONE / ATTENTION / CONNECTED / SESSION_END / KEY）离线生成为 PCM，数据表在 `device/main/tone_pcm.h`。

### 3.2 手机第二屏（网络屏）

浏览器打开 `http://<电脑IP>:8080/device-screen` 即可，无需 APK、无需蓝牙。
Android 壳只是把这个页面装进 WebView，入口和配置见 `client/android/BLE_SCREEN.md`。

- **横屏**：三列常显——左：配额环 + 运行详情；中：会话列表 + 管线摘要；右：今日消耗 + 模型条。
- **竖屏**：自动切单列纵向滚动，仍保留全部面板；提问/审批变底部抽屉。
- **提问/审批**：弹窗覆盖，单选/多选回显「已选：xxx」，提交/跳过后回主机；状态帧不会把弹窗冲掉。
- **待机**：3 分钟无操作进待机屏；待机期间来提问或审批会自动唤醒。
- **电量**：浏览器支持 Battery API 时上报，充电标 ⚡。

横置手机 CSS 视口通常只有约 400px 高，页面在 `max-height:480px` 下走紧凑三列；会话过多时列内滚动，弹窗选项与按钮仍完整可见。设计稿见 `docs/ui-design/DESIGN.md` 与 `docs/ui-design/terminal-horizontal-*.html`。

## 4. 快速开始

### 4.1 启动主机端

**Windows**：双击 `server/start-host.bat`。默认重启已在跑的实例，监听 `0.0.0.0:8080`。

```bat
server\start-host.bat                 REM 重启（默认）
server\start-host.bat --no-restart    REM 仅在没有实例时启动
server\start-host.bat --stop          REM 停止
server\start-host.bat --status        REM 查看状态
set WEB_PORT=9090 && server\start-host.bat   REM 换端口
```

**macOS**：双击 `server/启动主机端.command`。TCC 蓝牙权限要求 GUI 前台会话，别从 IDE/后台 shell 启动，否则 CoreBluetooth 会被 `SIGABRT`。

源码直跑（Windows 调试用；需先装依赖）：

```bash
py -3 -m venv server/.venv
server/.venv/Scripts/python.exe -m pip install bleak pystray Pillow certifi
server/.venv/Scripts/python.exe server/wb_app.py --web-host 0.0.0.0 --web-port 8080
```

启动后：

- 本机控制台：`http://127.0.0.1:8080`
- 局域网控制台：`http://<电脑IP>:8080`
- 手机第二屏：`http://<电脑IP>:8080/device-screen`

**安全**：HTTP 服务无鉴权，`0.0.0.0` 下同网段任何设备都能访问/调用 `/api/start`、`/api/stop`。仅限可信局域网，公网暴露前必须加 token。详见 `server/API_AND_H5.md`。

### 4.2 ESP32-S3 上电

USB 或外接电源上电后设备自动 BLE 广播，主机端扫描到即连接（约 3~20 秒），随后 hello + 首帧状态。**不需要配网，没有 WiFi。**

### 4.3 手机第二屏

任选其一：

1. 手机浏览器直接打开 `http://<电脑IP>:8080/device-screen`（最简单）。
2. 安装 APK → 打开配置页填主机地址 → 进入网络屏模式。
3. adb 直接指定地址（绕过配置页）：

```bash
adb shell am start -n com.xiaozhi.wbboard/com.xiaozhi.wbboard.DeviceActivity \
  --es url http://192.168.0.89:8080
```

`--es url` 不会写回配置页，下次重启 Activity 需要再带一次。

## 5. 构建产物

| 产物 | 路径 | 重建命令 |
|---|---|---|
| 主机 exe | `server/dist/WorkBuddyHost.exe` | `cd server && .venv/Scripts/python.exe -m PyInstaller --noconfirm WorkBuddyHost.spec` |
| Android APK | `client/android/app/build/outputs/apk/debug/app-debug.apk` | `cd client/android && ./gradlew assembleDebug` |
| ESP32 固件 | `device/build/` | `cd device && idf.py build` |

`server/dist/`、`client/dist/` 和 `**/build/` 已 gitignore。PyInstaller 要用 `python.exe -m PyInstaller`，直接调 `pyinstaller.exe` 在当前环境会静默不执行。

## 6. 改固件

ESP-IDF v6.1 装在 `~/.espressif/v6.1/esp-idf`。

```bash
export IDF_PATH=~/.espressif/v6.1/esp-idf
source $IDF_PATH/export.sh
cd device
idf.py -DIDF_TARGET=esp32s3 build
idf.py -p /dev/cu.usbmodem21201 flash
idf.py -p /dev/cu.usbmodem21201 monitor      # Ctrl+] 退出
```

- 串口是 ESP32-S3 原生 USB-Serial/JTAG，形如 `/dev/cu.usbmodem*`。
- ⚠ 别用 `~/esp/esp-idf-v5.5.3`（工具链版本不匹配）；要用 `~/.espressif/v6.1/esp-idf` + `esp-15.2.0_20251204`。
- ⚠ 编译输出别接管道（`| tail` 会因回压挂死 ninja），重定向到文件。
- ⚠ 用 pyserial 打开串口会让设备重启；不要在等按键/看屏的窗口里开监听。
- 编译开关：`WB_BLE_ONLY=ON`（默认）、`WB_PREVIEW_DATA=OFF`（假数据版式自检）。

硬件要点见 `device/main/board_config.h`：I2S 音频脚（GPIO 4/5/6/7/15/16）不能调 `gpio_config()` 或加内部上下拉，否则功放出噪音。`device/probes/` 是独立探针工程，不进正式构建。

## 7. 测试与排查

```bash
./tests/run_all.sh       # 9 套件：5 个 Python + 4 个 C
```

覆盖路径编码、提问解码/作答分支、多选协商、转录扫描、usage 帧、待机页与固件侧多选降级。C 测试只链接核心层，不含依赖 LVGL 的 `wb_view.c`。

设备「有声音但没弹提问框」按序排查：

```bash
python3 tools/ask-debug/scan_ask_transcript.py
python3 tools/ask-debug/scan_ask_timeline.py
python3 tools/ask-debug/measure_ask_gap.py
python3 tools/ask-debug/verify_ask_scan.py
python3 tools/ask-debug/verify_ask_e2e.py
python3 tools/ask-debug/repro_ask_push.py
```

主机日志过滤 `[phone]` 看第二屏接入/断开；手机浏览器 F12 看 SSE 与上行 fetch。

## 8. 字库与提示音

屏幕出现方格时重生成字库：

```bash
python tools/fonts/gen_charset.py
python tools/fonts/gen_fonts.py
cd device && idf.py -DIDF_TARGET=esp32s3 build && idf.py -p <串口> flash
```

| 字号 | 变量 | 用途 | 字符集 |
|---|---|---|---|
| 12px | `font_cn_12` | 元信息、列表值、页脚 | 3828 字 |
| 16px | `font_cn_16` | 会话标题、行标题 | 3828 字 |
| 28px | `font_cn_28` | 大数字 | 232 字（刻意裁剪省 Flash） |

字体依赖：Windows `simhei.ttf` + `seguisym.ttf`；macOS `Arial Unicode.ttf` + `Apple Symbols.ttf`。`Hei.ttf` 缺 OS/2 表不能用，彩色 emoji 不支持。首次生成前 `cd tools && npm install --registry=https://registry.npmmirror.com`。

提示音生成（写入 `device/main/tone_pcm.h`，勿手改）：

```bash
python tools/tones/gen_tones_multistruct.py <素材.wav>
python tools/tones/gen_tones_from_wav.py <素材.wav>     # 对照用
```

素材在 `audio/candidates/`。

## 9. 已知限制

- 依赖主机端常开；主机停后设备 6 秒显示「离线」，数据保留不清零。
- 一次只连一台 BLE 设备；多设备需改 `server/wb_app.py` 的匹配逻辑。
- HTTP 控制台与第二屏无鉴权，仅可信局域网使用。
- 字库不含的字显示成方格，按第 8 节重生成。
- 国内装 ESP-IDF 需镜像：`IDF_GITHUB_ASSETS=dl.espressif.com/github_assets`；submodule 缺失可用 `tools/fetch_idf_submodules.py` 补。

## 10. 相关文档

- `server/API_AND_H5.md` — HTTP API 表、PWA 安装说明
- `client/android/BLE_SCREEN.md` — 手机第二屏协议、真机验证与踩坑
- `docs/ui-design/DESIGN.md` — 横向大屏视觉规范
- `docs/KEYMAP_PLAN.md` — 按键映射与交互设计
- `archive/README-legacy-http.md` — 已废弃的 WiFi/HTTP 设备架构
