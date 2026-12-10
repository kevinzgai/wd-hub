# -*- coding: utf-8 -*-
"""把「手机第二屏」从 BLE 改成网络通道（SSE 下行 + POST 上行）。幂等。

目的：Windows WinRT 蓝牙栈连 Android 随机地址设备时 service discovery
频繁卡死（已反复复现），手机屏改走局域网 HTTP；ESP32 主链路 BLE 不动。

改动点：
  1) 常量 + PhoneBus（跨线程订阅总线）
  2) AppState.phone_bus
  3) _write()：帧构造后先广播给网络屏，再走主 BLE（不再依赖 _ensure_ble 成功）
  4) run()：停掉 peer-watch（BLE 扫描手机）任务
  5) DaemonController.phone_uplink()：上行帧回投到 daemon loop
  6) _Handler：GET /device-screen、GET /api/phone/stream、POST /api/phone/uplink
  7) WorkBuddyHost.spec：把 device-screen.html 打进 exe
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "server", "wb_app.py")
SPEC = os.path.join(ROOT, "server", "WorkBuddyHost.spec")

with io.open(APP, "rb") as f:
    raw = f.read()
CRLF = raw.count(b"\r\n") > raw.count(b"\n") // 2
text = raw.decode("utf-8")
NL = "\r\n" if CRLF else "\n"
print("source: %s (%s)" % (APP, "CRLF" if CRLF else "LF"))


def norm(s):
    """脚本里统一用 \n 写锚点，按源文件换行风格归一化。"""
    return s.replace("\r\n", "\n").replace("\n", NL) if CRLF else s


def sub(old, new, label, count=1):
    global text
    old, new = norm(old), norm(new)
    n = text.count(old)
    if n != count:
        print("FAIL [%s]: expected %d occurrence(s), got %d" % (label, count, n))
        sys.exit(1)
    text = text.replace(old, new)
    print("ok [%s]" % label)


MARK = "PHONE_NET_PATCH_V1"

# ---- 1) 常量 + PhoneBus ----
anchor = '# 同一积分错误的最短重复打印间隔（其余合并计数），避免信封态每 60s 刷屏。\nCREDIT_ERR_REPEAT = 1800.0\n'
addition = anchor + norm('''
# ===================== 第二终端网络通道 =====================
# 手机屏走局域网 HTTP 而不是 BLE：Windows WinRT 连 Android 随机地址设备时
# get_gatt_services_async 会卡死（实测 6 次重试全超时），而手机侧 GATT 回调
# 正常——是 Windows 驱动竞态，非协议问题。改 HTTP 后彻底绕开。
# 主设备（ESP32）BLE 链路保持不变。
PHONE_SSE_PING_SEC = 15          # SSE 心跳间隔，兼作断线探测
PHONE_QUEUE_MAX = 64             # 单屏积压上限，超出丢最旧帧（只关心最新状态）


class PhoneBus:
    """网络第二屏订阅总线：daemon 线程广播，HTTP 线程 SSE 消费。

    用 queue.Queue 做跨线程边界（本身线程安全）；订阅集合用 Lock 保护。
    广播永不阻塞：队列满就丢最旧帧，宁可手机屏跳一帧也不拖慢主 BLE 推流。
    """
    def __init__(self, maxsize: int = PHONE_QUEUE_MAX):
        self._lock = threading.Lock()
        self._subs = set()
        self._maxsize = maxsize

    def subscribe(self) -> "queue.Queue":
        q = queue.Queue(maxsize=self._maxsize)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: "queue.Queue") -> None:
        with self._lock:
            self._subs.discard(q)

    def broadcast(self, data: bytes) -> int:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(data)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(data)
                except queue.Full:
                    pass
        return len(subs)

    def count(self) -> int:
        with self._lock:
            return len(self._subs)
''')
if MARK not in text:
    sub(anchor, addition, "constants+PhoneBus")

# ---- 2) AppState.phone_bus ----
anchor = '        self._lock = threading.Lock()\n        self.running = False\n'
if 'self.phone_bus = PhoneBus()' not in text:
    sub(anchor, anchor + '        # 网络第二屏（SSE）订阅总线，与 daemon/Web 两线程共享\n'
                        '        self.phone_bus = PhoneBus()\n', "AppState.phone_bus")

# ---- 3) _write() 解耦网络广播 ----
old = '''    async def _write(self, payload: dict) -> bool:
        if not await self._ensure_ble():
            return False
        # 取本地引用：这里到真正写之间还有一个 await（拿写锁），期间看门狗或
        # 语音轮询的写超时会调 _force_reset_ble() 把 self._ble 置空。老写法在
        # 锁后继续用 self._ble，会炸成 NoneType 属性错误，盖掉真正的失败原因。
        ble = self._ble
        if ble is None:
            return False
        data = json.dumps(payload, ensure_ascii=False).encode()
'''
new = '''    async def _write(self, payload: dict) -> bool:
        data = json.dumps(payload, ensure_ascii=False).encode()
        # 网络第二屏广播：放在 _ensure_ble() **之前**，这样即使 ESP32 主链路
        # 不在线/正在重连，手机屏也能收到状态与提问帧（两条链路彻底解耦）。
        # 语音帧不广播——手机屏最小闭环不处理音频。
        if data[:1] == b"{" and b'"voice"' not in data:
            self._st.phone_bus.broadcast(data)
        if not await self._ensure_ble():
            return False
        # 取本地引用：这里到真正写之间还有一个 await（拿写锁），期间看门狗或
        # 语音轮询的写超时会调 _force_reset_ble() 把 self._ble 置空。老写法在
        # 锁后继续用 self._ble，会炸成 NoneType 属性错误，盖掉真正的失败原因。
        ble = self._ble
        if ble is None:
            return False
'''
if '网络第二屏广播：放在 _ensure_ble()' not in text:
    sub(old, new, "_write() head")

old = '''            # 第二终端广播：同一帧非阻塞地写给手机。手机未连接/写失败都
            # 不影响主设备（create_task 隔离，异常在 _peer_write 内自吞）。
            # 语音帧（voice poll / 语音数据）不广播——手机最小闭环不处理音频。
            if data[:1] == b"{" and b'"voice"' not in data:
                asyncio.create_task(self._peer_write(data))
            return True
'''
if 'asyncio.create_task(self._peer_write(data))' in text:
    sub(old, '            return True\n', "_write() remove BLE peer broadcast")

# ---- 4) 停掉 peer-watch ----
old = '            asyncio.create_task(self._peer_watch_loop(), name="peer-watch"),\n'
new = ('            # peer-watch 已停用：手机第二屏改走网络（见 PhoneBus），\n'
       '            # 不再扫描/连接 WorkBuddy Phone 的 BLE GATT Server。\n')
if 'asyncio.create_task(self._peer_watch_loop(), name="peer-watch")' in text:
    sub(old, new, "disable peer-watch")

# ---- 5) DaemonController.phone_uplink ----
anchor = '    def send_test_approval(self) -> bool:\n'
if 'def phone_uplink(self' not in text:
    addition = norm('''    def phone_uplink(self, payload: dict) -> bool:
        """网络第二屏上行：把 JSON 帧回投到 daemon loop 走既有分发逻辑。

        HTTP handler 跑在 Web 线程，直接调 daemon._peer_dispatch_line 会在
        Future.set_result 上跨线程炸（asyncio Future 非线程安全），必须用
        call_soon_threadsafe 回到 daemon loop。
        """
        loop, daemon = self._loop, self._daemon
        if loop is None or daemon is None or not isinstance(payload, dict):
            return False
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        loop.call_soon_threadsafe(daemon._peer_dispatch_line, raw)
        return True

''')
    sub(anchor, addition + anchor, "controller.phone_uplink")

# ---- 6) _Handler 方法 + 路由 ----
anchor = 'class _Handler(BaseHTTPRequestHandler):\n    def log_message(self, *args):  # 关闭默认请求日志\n        pass\n'
if 'def _phone_stream(self)' not in text:
    addition = anchor + norm('''
    # ---------- 网络第二屏（SSE） ----------
    def _device_screen_html(self) -> bytes:
        """读设备屏 H5：exe 里从 _MEIPASS，源码里从 assets 相对路径。"""
        base = getattr(sys, "_MEIPASS", None)
        if base:
            path = os.path.join(base, "device-screen.html")
        else:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "client", "android", "app", "src", "main",
                                "assets", "device-screen.html")
        try:
            with open(path, "rb") as f:
                return f.read()
        except OSError:
            return ("<!-- device-screen.html not found: %s -->" % path).encode()

    def _sse_write(self, chunk: bytes) -> bool:
        try:
            self.wfile.write(chunk)
            self.wfile.flush()
            return True
        except Exception:
            return False

    def _phone_stream(self) -> None:
        """SSE 长连接：daemon 广播的帧推给手机屏，心跳兼断线探测。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        bus = self.server.app_state.phone_bus
        q = bus.subscribe()
        self.server.app_state.log("[phone] 网络屏接入（%d 块在线）" % bus.count())
        try:
            hello = {"type": "hello", "fw": "1.0.0-net", "caps": 8}
            self._sse_write(b"data: " + json.dumps(hello).encode() + b"\\n\\n")
            while True:
                try:
                    data = q.get(timeout=PHONE_SSE_PING_SEC)
                except queue.Empty:
                    if not self._sse_write(b": ping\\n\\n"):
                        break
                    continue
                # SSE 的 data 行不能含换行；帧是单行 JSON，直接拼接。
                if not self._sse_write(b"data: " + data + b"\\n\\n"):
                    break
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            bus.unsubscribe(q)
            self.server.app_state.log("[phone] 网络屏断开（剩 %d 块）" % bus.count())
''')
    sub(anchor, addition, "handler phone methods")

# do_GET 路由
anchor = '        if self.path == "/api/status":\n'
if 'self.path == "/device-screen"' not in text:
    addition = norm('''        if self.path == "/device-screen":
            self._send(200, self._device_screen_html(), "text/html; charset=utf-8")
            return
        if self.path == "/api/phone/stream":
            self._phone_stream()
            return
''')
    sub(anchor, addition + anchor, "GET routes")

# do_POST 路由
anchor = '        if self.path == "/api/login":\n'
if 'self.path == "/api/phone/uplink"' not in text:
    addition = norm('''        if self.path == "/api/phone/uplink":
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("not object")
            except Exception:
                self._send(400, b'{"ok":false,"err":"bad body"}',
                           "application/json; charset=utf-8")
                return
            ok = self.server.controller.phone_uplink(body)
            self._send(200, json.dumps({"ok": ok}).encode(),
                       "application/json; charset=utf-8")
            return
''')
    sub(anchor, addition + anchor, "POST route /api/phone/uplink")

# ---- 7) spec datas ----
with io.open(SPEC, "rb") as f:
    spec_raw = f.read()
spec_text = spec_raw.decode("utf-8")
if "device-screen.html" not in spec_text:
    old = "    datas=[],"
    if old not in spec_text:
        print("FAIL [spec]: datas=[] anchor not found")
        sys.exit(1)
    spec_text = spec_text.replace(
        old,
        "    datas=[('../client/android/app/src/main/assets/device-screen.html', '.')],",
        1)
    with io.open(SPEC, "wb") as f:
        f.write(spec_text.encode("utf-8"))
    print("ok [spec datas]")
else:
    print("skip [spec datas] already patched")

with io.open(APP, "wb") as f:
    f.write(text.encode("utf-8"))
print("DONE: %s patched" % APP)
