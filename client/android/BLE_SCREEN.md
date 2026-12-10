# 安卓手机作为第二块网络屏

把手机变成一块和 ESP32 并列的 WorkBuddy 屏：主机 (`server/wb_app.py`) 的每一帧同时广播给
本地设备屏（ESP32，BLE 主链路原逻辑不动）和手机（副链路，**走局域网 HTTP**）。
手机上的按键回传与设备等价。

## 为什么从 BLE 改成网络

第一版用 BLE GATT Server 复刻 ESP32 固件协议（手机广播 `WorkBuddy Phone`，主机 bleak 连接），
真机联调能连上、能收帧，但 **Windows WinRT 蓝牙栈连接 Android 随机地址设备极不稳定**：
`connect()` 卡在 `get_gatt_services_async` 超时，6 次重试全失败；手机侧 GATT 回调却正常
（MTU=517、收到连接），确认是 Windows 驱动竞态，非协议问题。系统里同时存在的经典蓝牙
`BTHENUM` 节点和 BLE `BTHLE` 节点互相抢连，禁用/移除节点均被系统拒绝访问。

改为 HTTP 后彻底绕开 Windows 蓝牙栈，且手机**浏览器直接打开即可**，不依赖 APK 或蓝牙权限。

## 一、通信模型

```
                     ┌─ BLE ──► ESP32-S3 屏（主链路，逻辑不动）
WorkBuddy 数据 ─► wb_app.py ─┤
                     └─ HTTP ─► 手机「网络屏模式」（副链路）
                                  ├─ SSE  GET  /api/phone/stream   下行帧
                                  ├─ POST  /api/phone/uplink       上行帧
                                  └─ GET   /device-screen          页面（服务端托管）
```

- **下行帧**：`_write()` 构造帧后**先**广播给 `PhoneBus` 的所有 SSE 订阅者，再走主 BLE。
  广播在 `_ensure_ble()` **之前**，所以 ESP32 离线/重连时手机屏照样收到状态和提问帧，
  两条链路彻底解耦。语音帧（`voice`）不广播。
- **上行帧**：H5 `fetch POST /api/phone/uplink` → controller 用 `call_soon_threadsafe`
  回投到 daemon loop → 复用既有 `_peer_dispatch_line()`：`hello` 握手、`key` 审批/跳过、
  `ask_answer` 作答、`battery` 电量、`ack` 回执。key/ask_answer 是全局意图，与设备等价。
- **断线重连**：EventSource 自带自动重连；重连后服务端再发 `hello`，H5 重置连接态。
- **SSE 心跳**：15s 无帧发 `: ping`，兼作连接探测；单屏队列上限 64 帧，积压丢最旧。

## 二、手机端怎么用

**方式 A（最简单，浏览器）**：手机和电脑同一局域网，浏览器打开
`http://<电脑IP>:8080/device-screen`，自动连接，无需安装任何东西。

**方式 B（APK 入口）**：
1. 编译安装 `client/android/app/build/outputs/apk/debug/app-debug.apk`
2. 打开 App → 配置页输入 `http://<电脑IP>:8080` 并保存
3. 长按返回键进设置页 → 点「进入网络屏模式」
4. 也可 adb 直接指定地址：`am start -n com.xiaozhi.wbboard/.DeviceActivity --es url http://192.168.0.89:8080`

连接成功后：
- **横屏**（大屏/车机/横置手机）：三列常显——左：配额环 + 运行详情；中：会话列表 + 管线摘要；右：今日消耗 + 模型条。
- **竖屏**（手机拿在手里）：自动切成单列纵向滚动，仍保留全部面板；提问弹窗改底部抽屉。
- **提问**：收到 `ask` 帧自动弹出，勾选后底部回显「已选：xxx」→ 提交或跳过；状态帧不会把弹窗冲掉。
- **审批**：收到 `approval` 帧弹出命令原文 + 允许/拒绝；待机屏期间来提问或审批会自动唤醒。
- **待机**：3 分钟无操作进入待机屏（时间/日期/电量），任意触摸唤醒，与 ESP32 固件超时一致。

横置手机 CSS 视口通常只有 400px 左右高，页面在 `max-height:480px` 下走紧凑三列密度，
会话列表超长时在列内滚动，不会被卡片硬裁；弹窗 4 选项 + 按钮在矮屏下也能一屏显示。

返回键退出网络屏模式。

## 三、改动清单（幂等脚本注入）

| 文件 | 注入脚本 | 内容 |
|---|---|---|
| `server/wb_app.py` | `tools/patch_phone_net.py` | `PhoneBus` 订阅总线、`_write()` 前置广播、停 `peer-watch` task、`DaemonController.phone_uplink()`、3 个 HTTP 路由 |
| `server/WorkBuddyHost.spec` | 同上 | `datas` 带上 `device-screen.html` |
| `client/.../assets/device-screen.html` | `tools/patch_device_h5_net.py` | `EventSource` 收帧、`fetch` 上行、hello 帧处理 |
| `client/.../DeviceActivity.java` | 手写 | 改加载 `http://<主机>/device-screen`，去掉 BLE 权限；支持 `--es url` 传参 |

主链路的 `_ensure_ble` / `_ble` / `_address` / `_device_watch_loop` / `_dispatch_obj` 一概未动。
旧的 BLE peer 方法（`_peer_ensure` / `_peer_write` / `_find_phone` 等）保留为死代码，
`peer-watch` task 已不再注册，方便回滚对照。

## 四、范围

- ✅ hello 握手 / status_list 状态 / credit 积分 / usage 今日消耗 / ask 提问 / ask_answer 作答 / key 审批回传 / battery 电量 / msg 提示 / cfg ack
- ✅ 断线自动重连（EventSource）/ 提问页优先于状态帧（修复第一版"弹窗被状态帧秒关"的 bug）
- ❌ 语音上行（手机最小闭环不处理音频）

## 五、验证（2026-12-10 真机端到端通过）

真机 `R4HU95XOLNT8JR6L`（adb: `D:/HBuilderX/plugins/launcher-tools/tools/adbs/adb.exe`），
服务端从源码启动、APK 覆盖安装后：

1. SSE 端点收到 `hello` + `status_list`（3 条真实会话）→ 截图 `scripts/screenshots/net-device-enter.png`
2. `POST /api/test-ask` → SSE 收到 `ask` 帧 → 手机**弹出提问选择页**
   （问题文字 + 4 个选项 + 提交/跳过按钮）→ `scripts/screenshots/net-device-ask.png`
3. 点选「production 生产环境」→ 提交 → 服务端日志：
   `设备作答 #2 有效但无归属会话（选项：production 生产环境），未投递`
   → 界面恢复会话列表、底部"答案已提交" → `scripts/screenshots/net-device-answered.png`
4. 上行非法 body 返回 HTTP 400

排错入口：主机日志过滤 `[phone]`（接入/断开）与「测试提问/设备作答」；
手机用浏览器打开时按 F12 看 SSE 连接与 fetch 请求。

**横屏紧凑布局复验（同日 16:22–16:33）**：真机 1600×720（CSS 视口约 903×407）锁定横屏后，
三列齐整、3 条会话完整、无截断；`/api/test-ask` 4 选项一屏可见，点选后提示「已选：production 生产环境」，
提交后弹窗关闭、底栏回显「答案已提交」；`/api/test-approval` 长命令换行正常，
选「允许执行」提交后底栏回显「审批已提交: yes」。竖屏恢复后提问改为底部抽屉。
截图：`scripts/screenshots/final-land-main.png`、`final-land-ask5.png`、`final-land-appr.png`、`hz-v3.png`。
