# firmware-power · 功率屏 + Vokie 语音输入

ESP32-S3（星智 1.54TFT，240×240）独立固件。两条链路并行，互不干扰：

| 功能 | 链路 | 周期 |
|---|---|---|
| 功率屏 | `GET http://<PC>:8766/api/power` → LVGL | 2 s |
| 语音输入 | 按住 BOOT → I2S 麦克风 → `ws://<PC>:8767/vokie` → Vokie 插件 | 按住期间连续 |

## 按键

| 操作 | 行为 |
|---|---|
| 按住 BOOT ≥400 ms | 开始录音，松手立即发送（前 400 ms 由预滚补齐，不会丢字头） |
| 快速点按 BOOT | 完整 / 紧凑两态切换 |
| 灭屏时任意按一下 | 只点亮屏幕，本次不切版式、不录音 |
| 未连上插件时按住 | 屏上提示「语音未连接」，1.5 s 后消失 |

阈值为什么是 400 ms：150 ms 时一次普通点击（物理按压常见 120~200 ms）会被当成录音。
抬阈值的同时加了预滚 —— 按键去抖通过（40 ms）就开始采集写环形缓冲，长按成立时
不清空直接发，所以第一个字不会被切掉。

原来的「长按循环背光」已取消 —— 它和「按住说话」抢同一个手势，长按会先把灯调了
再说不出话。亮度固定为 `CONFIG_POWER_BACKLIGHT`。

## 熄屏 / 变暗

空闲分两级降下去，两级的计时都从最后一次按键算：

| 阶段 | 空闲时长 | 背光 | 屏上内容 | 渲染 |
|---|---|---|---|---|
| 正常 | — | 80% | 功耗数据 | 20 ms 一帧 |
| 变暗 | `CONFIG_POWER_DIM_MS`（默认 600000 ms = 10 分钟） | `CONFIG_POWER_DIM_BACKLIGHT`（默认 20%） | 顶栏 + 琥珀眼睛动画 | 60 ms 一帧 |
| 熄灭 | `CONFIG_POWER_SCREEN_OFF_MS`（默认 3600000 ms = 1 小时） | 0 | 同变暗（但动画暂停） | 500 ms 心跳，停掉数据刷新 |

变暗后数据控件全部隐藏，屏上只剩顶栏（在线状态 + 电量）和一对琥珀眼睛：眨眼、
视线漂移、待机满 3 分钟开始犯困（睑线降到 44%、偶尔点一下头）。眼睛画布 204×82
RGB565 = 32 KB，走 PSRAM；静止时不重算也不重绘，平均开销接近 0。见 `main/power_eyes.c`
（从 WorkBuddy 看板的 `firmware/main/wb_eyes.c` 移植，只把配色换成琥珀单色磷光）。

熄屏档会把眼睛定时器停掉 —— 背光已经是 0，看不见的像素不算。

计时都从最后一次按键算起，不是从上一级算起 —— 变暗那一刻不会把熄屏的倒计时重新拨回去。
任一级期间录音都不生效（录音时不会变暗也不会熄屏）。任一级状态下按一下按键只负责点亮，
不会顺带切版式或开始录音。

这是这台设备最划算的省电手段：背光 80% 约 25 mA，占整机四分之一，而换 BLE 只省
13 mA 还要自带 native helper（Vokie 的 BLE 适配目前只有 macOS 后端）。

## 配置（改 `sdkconfig`，不是 `sdkconfig.defaults`）

```
CONFIG_POWER_WIFI_SSID="SCB"
CONFIG_POWER_WIFI_PASS="12345677"
CONFIG_POWER_SERVICE_URL="http://192.168.0.89:8766/api/power"
CONFIG_POWER_VOKIE_HOST="192.168.0.89"      # 跑 Vokie 插件的那台 PC
CONFIG_POWER_VOKIE_PORT=8767
CONFIG_POWER_VOKIE_PATH="/vokie"
CONFIG_POWER_MIC_GAIN=400                    # 嫌小就调大，爆音就调小
CONFIG_POWER_BACKLIGHT=80                    # 亮屏亮度（0-100）
CONFIG_POWER_DIM_MS=600000                   # 空闲 10 分钟变暗；0 = 不变暗
CONFIG_POWER_DIM_BACKLIGHT=20                # 变暗后的亮度
CONFIG_POWER_SCREEN_OFF_MS=3600000           # 空闲 1 小时熄屏；0 = 不熄屏
```

## 编译与烧录

```
build.bat              :: cmake reconfigure + ninja（不要用 idf.py build，会把 gcc 挂死）
flash.bat COM5
```

## 硬件事实

- 麦克风 I2S：WS=GPIO4 / BCLK=GPIO5 / DIN=GPIO6，**与喇叭（15/16/7）是两套独立时钟**
- 上电会打印一次麦克风自检：`麦克风自检: N 采样 RMS=... 峰值=... (有信号)`
  峰值长期 <40 说明 mic 没供电或引脚不对，别往下猜
- 板子经二级路由 NAT 出网（`192.168.3.x` → WAN `192.168.0.104`），访问 PC 的 8766/8767 实测可达

## 为什么推裸 PCM 而不是 Opus

Opus 编码要 `esp_audio_codec`（约 150 KB Flash + 初始化需约 25 KB 连续内部内存），
而 16 kHz 单声道 s16le 只有 32 KB/s，局域网毫无压力。少一个组件、少一条内存约束、
少一处失败点，插件侧只多一个 20 行的分支。

## 线程

- `vokie-mic`：录音期间连续读 I2S 写 ring buffer。必须独立成任务 —— 和发送串在一条
  任务里时，send 的耗时会让人为读取落后于硬件速率，最终撑爆 DMA 缓冲。
- `vokie-net`：连接管理 + 状态机 + 从 ring 取帧发送。
- ring 满了丢最旧：宁可少一帧，也不阻塞录音。
