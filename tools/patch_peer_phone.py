# -*- coding: utf-8 -*-
"""给 server/wb_app.py 注入「安卓手机作为第二块 BLE 屏」支持（幂等）。

设计原则（改动风险最低）：
  1. ESP32 主链路（self._ble / self._address / _ensure_ble / _write / _device_watch_loop）
     一行不改 —— 避免动到那 8000 行里大量踩坑注释对应的行为。
  2. 新增独立的副设备通道：self._peer_ble / _peer_address + 自己的连接/看护/上行解析。
  3. 下行广播：在 _write() 成功 return 前，create_task 把同一帧写给手机（非阻塞，
     手机掉线/写失败绝不影响主设备，也不计入主设备的写超时计数）。
  4. 上行：手机 notify 走独立回调，只认 hello/key/ask_answer/battery —— 其中 key
     与 ask_answer 直接复用主设备的全局处理（审批与作答是全局意图，谁按都算），
     hello 的能力位不覆盖主设备（防止把手机 caps 误当成 ESP32 的）。

广播名用 "WorkBuddy Phone"，与两套固件主名区分；手机端 GATT Server 必须用此名广播。

用法：server/.venv/Scripts/python.exe tools/patch_peer_phone.py
重复运行安全（每段有锚点，已注入会跳过）。
"""
import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "server", "wb_app.py")

raw = io.open(TARGET, encoding="utf-8", newline="").read()
crlf = "\r\n" in raw
s = raw.replace("\r\n", "\n")

changed = 0

def inject_once(anchor: str, block: str, tag: str, before: bool = False):
    """在 anchor 首次出现处插入 block（默认之后；before=True 则之前）。

    幂等判据：block 的首行（去空白）若已在文件中出现，说明注入过，跳过。
    （不能用 tag 判断——tag 只是日志标签，并未写进目标文件。）
    """
    global s, changed
    marker = next((ln.strip() for ln in block.split("\n") if ln.strip()), "")
    if marker and marker in s:
        print("SKIP (already injected):", tag)
        return
    n = s.count(anchor)
    assert n == 1, "anchor count=%d for %s" % (n, tag)
    s = s.replace(anchor, (block + "\n" + anchor) if before else (anchor + "\n" + block), 1)
    changed += 1
    print("OK injected:", tag)

# ---- 1) 常量 ----
inject_once(
    'DEVICE_NAME = DEVICE_NAMES[0]',
    '''# 安卓手机作为第二块屏的广播名（手机端 GATT Server 用此名广播）。
# 与主设备两套固件名区分开：主设备扫描仍只认 DEVICE_NAMES，手机由独立看护循环
# 用这个名字单独扫，避免主机在"先扫到谁就连谁"上产生歧义。
PHONE_DEVICE_NAME = "WorkBuddy Phone"
PHONE_CONN_FAILS_BEFORE_RESCAN = 3
# BLE connect / get_services 的兜底超时（主链路与手机副链路共用）。
# 定义在主链路常量区附近，避免副链路 connect() 在链路异常时永久挂起。
CONNECT_TIMEOUT = 15.0''',
    "CONST:PHONE_DEVICE_NAME",
)

# ---- 2) __init__ 新增副设备状态 ----
inject_once(
    "        self._cfg_unsupported_logged: bool = False",
    '''        # ---- 第二终端：安卓手机（GATT Server 模拟 ESP32 屏）----
        # 与主设备完全隔离的一套句柄/地址/上行缓冲。主设备逻辑不读这些字段。
        self._peer_ble = None
        self._peer_address: str = ""
        self._peer_rx_buf = bytearray()
        self._peer_conn_fails: int = 0
        self._peer_reconnect_not_before: float = 0.0
        self._peer_conn_gen: int = 0
        self._peer_connected: bool = False''',
    "INIT:peer fields",
)

# ---- 3) _write() 成功路径广播给手机 ----
# 锚点用 daemon 专属的 timeout 日志行唯一定位（语音轮询用 "[voice] 轮询"，
# 那个 _note_write_ok 块不能碰）。广播必须放在 return True 之前、只成功时发。
_write_anchor = '''            self._note_write_ok()
            return True
        except asyncio.TimeoutError:
            await self._note_write_timeout(f"[daemon] {payload.get('type') or 'frame'}")'''
inject_once(
    _write_anchor,
    '''            # 第二终端广播：同一帧非阻塞地写给手机。手机未连接/写失败都
            # 不影响主设备（create_task 隔离，异常在 _peer_write 内自吞）。
            # 语音帧（voice poll / 语音数据）不广播——手机最小闭环不处理音频。
            if data[:1] == b"{" and b'"voice"' not in data:
                asyncio.create_task(self._peer_write(data))
            return True''',
    "WRITE:broadcast to phone",
    before=False,
)
# 上面注入后锚点的 return True 会重复——需要删掉锚点自带的那个。
# 用精确替换：注入块末尾的 return True\n + 原锚点尾部 = 两个连续 return True。
_dup = '''                asyncio.create_task(self._peer_write(data))
            return True
            return True
        except asyncio.TimeoutError:'''
_fix = '''                asyncio.create_task(self._peer_write(data))
            return True
        except asyncio.TimeoutError:'''
if _dup in s:
    s = s.replace(_dup, _fix, 1)
    print("OK dedup return True")

# ---- 4) 新增副设备方法：插在 _force_reset_ble 之前 ----
peer_methods = '''    # ==================== 第二终端：安卓手机 ====================
    # 手机端实现与 wb_ble.c 相同的 GATT Server（同 UUID、同帧格式），主机这边
    # 把它当"另一块屏"：下行广播、上行按全局意图处理。与 ESP32 主链路解耦，
    # 手机掉线不会触发主设备的任何重连/超时逻辑。

    def _peer_log(self, msg: str) -> None:
        self._log("[phone] " + msg)

    async def _peer_disconnected_cb(self, _ble) -> None:
        self._peer_connected = False
        self._peer_log(f"链路断开 {self._peer_address}")

    async def _find_phone(self) -> str:
        """按广播名扫描手机（不写进全局 DEVICE_NAMES，主设备扫描不受影响）。"""
        from bleak import BleakScanner
        self._peer_log(f"扫描 {PHONE_DEVICE_NAME} ...")
        found = await BleakScanner.discover(timeout=SCAN_TIMEOUT, return_adv=True)
        pairs = found.values() if isinstance(found, dict) else found
        for d, adv in pairs:
            name = ((getattr(adv, "local_name", "") if adv else "") or d.name or "").strip()
            if name and (name == PHONE_DEVICE_NAME or PHONE_DEVICE_NAME in name):
                self._peer_log(f"找到 {name} @ {d.address}")
                return d.address
        raise RuntimeError(f"未找到 {PHONE_DEVICE_NAME}")

    async def _peer_ensure(self) -> bool:
        if self._peer_ble is not None and self._peer_ble.is_connected:
            return True
        if time.monotonic() < self._peer_reconnect_not_before:
            return False
        if not self._peer_address:
            return False
        try:
            from bleak import BleakClient
            client = BleakClient(self._peer_address, self._peer_disconnected_cb,
                                 timeout=CONNECT_TIMEOUT)
            await client.connect()
            try:
                await asyncio.wait_for(client.get_services(), timeout=CONNECT_TIMEOUT)
            except Exception:
                pass
            await client.start_notify(CHAR_UUID, self._on_peer_notify)
            self._peer_ble = client
            self._peer_connected = True
            self._peer_conn_gen += 1
            self._peer_conn_fails = 0
            self._peer_log(f"BLE 已连接 {self._peer_address}")
            return True
        except Exception as exc:
            self._peer_ble = None
            self._peer_connected = False
            self._peer_conn_fails += 1
            self._peer_log(f"连接失败: {exc}")
            if self._peer_conn_fails >= PHONE_CONN_FAILS_BEFORE_RESCAN:
                self._peer_address = ""
                self._peer_conn_fails = 0
                self._peer_log("连续失败，退回扫描")
            return False

    async def _peer_write(self, data: bytes) -> None:
        """写帧给手机。异常自吞，绝不向上抛、绝不碰主设备状态。"""
        if not await self._peer_ensure():
            return
        ble = self._peer_ble
        if ble is None:
            return
        try:
            await asyncio.wait_for(
                ble.write_gatt_char(CHAR_UUID, data, response=True),
                timeout=WRITE_TIMEOUT)
        except Exception as exc:
            # 手机掉线是常态（随手锁屏/离开），降噪：只在真连着时报告。
            if self._peer_connected:
                self._peer_log(f"写帧失败 {len(data)}B: {exc}")

    def _on_peer_notify(self, _sender: int, data: bytearray) -> None:
        """手机上行：按 '\\n' 拼行（与固件上行格式一致），逐行分发。"""
        self._peer_rx_buf.extend(data)
        while True:
            cut = self._peer_rx_buf.find(b"\\n")
            if cut < 0:
                break
            raw = bytes(self._peer_rx_buf[:cut])
            del self._peer_rx_buf[:cut + 1]
            if raw.strip():
                self._peer_dispatch_line(raw)
        if len(self._peer_rx_buf) > MAX_LINE_BYTES:
            self._peer_rx_buf.clear()

    def _peer_dispatch_line(self, raw: bytes) -> None:
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return
        try:
            obj = json.loads(text)
        except (ValueError, UnicodeDecodeError):
            self._peer_log(f"非 JSON 上行: {text[:40]}")
            return
        if not isinstance(obj, dict):
            return
        t = obj.get("type")
        if t == "hello":
            # 只登记日志，不覆盖主设备的 device_caps/fw（那是 ESP32 的能力位）。
            self._peer_log(f"握手 fw={obj.get('fw')} caps=0x{_as_int(obj.get('caps')):x}")
            return
        if t == "key":
            # 审批按键是全局意图：手机按了和 ESP32 按了等价，直接认领 Future。
            aid = obj.get("approval_id")
            fut = self._notify_events.get(aid) if isinstance(aid, int) else None
            if fut is not None and not fut.done():
                fut.set_result(obj.get("key"))
                self._peer_log(f"审批按键 #{aid}={obj.get('key')}")
            return
        if t == "ask_answer":
            # 作答走同一个全局处理函数（它只依赖当前显示的提问态，不区分设备）。
            self._handle_ask_answer(obj)
            return
        if t == "battery":
            # 手机电量不写主设备状态栏（那是设备的电量），只记日志。
            if isinstance(obj.get("soc"), int):
                self._peer_log(f"电量 {obj['soc']}%")
            return
        if t == "ack":
            return
        self._peer_log(f"未处理上行 type={t}")

    async def _peer_watch_loop(self) -> None:
        """后台保持手机连接：无地址则扫描，有地址则保持/重连。"""
        # 手机是可选终端，开机晚于 daemon 很正常；先给主设备一点时间扫自己的。
        await asyncio.sleep(3.0)
        while not self._stop.is_set():
            if self._st.search_paused:
                await asyncio.sleep(1.0)
                continue
            if self._peer_address:
                ble = self._peer_ble
                if ble is None or not ble.is_connected:
                    await self._peer_ensure()
                await asyncio.sleep(WATCH_INTERVAL)
            else:
                self._peer_log("未配置地址，扫描中…")
                await asyncio.sleep(0.5)  # 主设备扫描占用蓝牙时让一拍
                try:
                    self._peer_address = await self._find_phone()
                except Exception as exc:
                    self._peer_log(f"扫描未完成: {exc}")
                await asyncio.sleep(RESCAN_INTERVAL)

'''
inject_once(
    "    async def _force_reset_ble(self) -> None:",
    peer_methods,
    "METHODS:peer (phone channel)",
    before=True,
)

# ---- 5) run() 里启动看护 task ----
inject_once(
    '            asyncio.create_task(self._device_watch_loop(), name="watch"),',
    '            asyncio.create_task(self._peer_watch_loop(), name="peer-watch"),',
    "RUN:peer watch task",
)

out = s.replace("\n", "\r\n") if crlf else s
io.open(TARGET, "w", encoding="utf-8", newline="").write(out)
print("DONE. injected=%d block(s)." % changed)
