# -*- coding: utf-8 -*-
"""给 server/wb_app.py 注入 PWA 支持（幂等：重复运行不会重复注入）。"""
import base64
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "host" / "wb_app.py"

raw = APP.read_bytes()
crlf = b"\r\n" in raw
s = raw.decode("utf-8").replace("\r\n", "\n")


def once(old: str, new: str, label: str) -> None:
    n = s.count(old)
    assert n == 1, "%s: count=%d" % (label, n)


def inject(old: str, new: str, label: str) -> None:
    global s
    n = s.count(old)
    if n == 0:
        # 已注入过则跳过（用 new 作为幂等标记）
        if s.count(new) == 1:
            print("skip (already):", label)
            return
        raise AssertionError("%s: anchor missing" % label)
    assert n == 1, "%s: count=%d" % (label, n)
    s = s.replace(old, new)
    print("injected:", label)


# ---------------------------------------------------------------------------
# 1) PWA 常量块，插在 Web UI 前端段之前
# ---------------------------------------------------------------------------
PWA_BLOCK = r'''
# ===================== PWA / 局域网 H5 =====================
# 让局域网设备把控制台「安装」到主屏幕：浏览器以 standalone 全屏打开，
# 数据与操作仍走同源 /api/*，不新增任何外部依赖。
# 图标 base64 内嵌，避免 PyInstaller 打包时漏掉数据文件。
def _make_pwa_icon(size: int) -> str:
    """生成暗底 + 青色圆环 + W 字的 PWA 图标，返回 base64 PNG。"""
    try:
        import io
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return ""
    im = Image.new("RGB", (size, size), (11, 14, 19))
    d = ImageDraw.Draw(im)
    pad = int(size * 0.10)
    box = (pad, pad, size - pad, size - pad)
    ring = max(2, int(size * 0.035))
    d.ellipse(box, outline=(34, 211, 238), width=ring)
    # 内部两段弧线，呼应设备屏保的极简环
    d.arc((pad + ring * 3, pad + ring * 3, size - pad - ring * 3, size - pad - ring * 3),
          205, 335, fill=(103, 232, 249), width=max(2, int(size * 0.022)))
    txt = "W"
    fp = None
    for cand in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/seguisb.ttf"):
        if os.path.exists(cand):
            fp = cand
            break
    try:
        font = ImageFont.truetype(fp, int(size * 0.40)) if fp else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()
    bb = d.textbbox((0, 0), txt, font=font)
    d.text(((size - (bb[2] - bb[0])) / 2, (size - (bb[3] - bb[1])) / 2 - bb[1]),
           txt, font=font, fill=(232, 238, 247))
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


_PWA_ICON_192 = _make_pwa_icon(192)
_PWA_ICON_512 = _make_pwa_icon(512)

PWA_MANIFEST = {
    "name": "WORKBUDDY 看板",
    "short_name": "WorkBuddy",
    "description": "局域网设备状态看板与任务遥控",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#0b0e13",
    "theme_color": "#0b0e13",
    "lang": "zh-CN",
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
}

# Service Worker：只缓存应用外壳（HTML/图标/清单），API 一律网络优先，
# 避免离线时把旧会话/积分区当成实时数据显示。HTTP 局域网下 SW 可注册
#（localhost 与 127.0.0.1 属安全上下文；局域网 IP 需 Chrome 允许或 HTTPS）。
SHELL_CACHE = "wb-shell-v1"
SWS_JS = """
const CACHE = '%s';
const SHELL = ['/', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(
    ks.filter(k => k !== CACHE).map(k => caches.delete(k))
  )).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (u.origin !== location.origin) return;
  if (u.pathname.startsWith('/api/')) return;  // 实时数据不缓存
  e.respondWith(
    fetch(e.request).then(r => {
      if (r && r.ok) { const cp = r.clone(); caches.open(CACHE).then(c => c.put(e.request, cp)); }
      return r;
    }).catch(() => caches.match(e.request).then(r => r || caches.match('/')))
  );
});
""" % SHELL_CACHE

'''
inject("\n# ===================== Web UI 前端 =====================\n",
       "\n" + PWA_BLOCK + "# ===================== Web UI 前端 =====================\n",
       "PWA 常量块")

# ---------------------------------------------------------------------------
# 2) 页面 head 注入 PWA meta / manifest link
# ---------------------------------------------------------------------------
inject("""<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WORKBUDDY 控制台 · AIWK 本地服务</title>""",
       """<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0b0e13">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="WorkBuddy">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="apple-touch-icon" href="/icon-192.png">
<title>WORKBUDDY 控制台 · AIWK 本地服务</title>""",
       "head PWA meta")

# ---------------------------------------------------------------------------
# 3) 页面底部注册 Service Worker（容错，失败不影响控制台）
# ---------------------------------------------------------------------------
inject("""setInterval(refreshWbLive, 10000);
</script>""",
       """setInterval(refreshWbLive, 10000);
// PWA: 注册失败（如旧浏览器/权限限制）不影响控制台使用。
if('serviceWorker' in navigator && location.protocol !== 'file:'){
  addEventListener('load', ()=> navigator.serviceWorker.register('/sw.js').catch(()=>{}));
}
</script>""",
       "SW 注册")

# ---------------------------------------------------------------------------
# 4) _send 增加 CORS（局域网 H5 跨域取数用），并支持自定义头
# ---------------------------------------------------------------------------
inject("""    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)""",
       """    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # 局域网 H5 可能从不同源加载，放开 CORS；本服务无鉴权且仅内网使用，
        # 公网部署时请加 token 校验（见 README）。
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        # 默认不缓存（API/页面实时性优先）；extra 可显式覆盖该头（图标走缓存）。
        extra = dict(extra or {})
        if "Cache-Control" not in extra:
            extra["Cache-Control"] = "no-store"
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)""",
       "_send CORS")

# ---------------------------------------------------------------------------
# 5) do_GET 静态路由
# ---------------------------------------------------------------------------
inject("""    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):""",
       """    def do_GET(self) -> None:
        # PWA 静态资源：清单 / Service Worker / 图标。全部内存生成，
        # 不读磁盘，PyInstaller 单文件 exe 直接可用。
        if self.path == "/manifest.webmanifest":
            self._send(200, json.dumps(PWA_MANIFEST, ensure_ascii=False).encode("utf-8"),
                       "application/manifest+json; charset=utf-8")
            return
        if self.path == "/sw.js":
            self._send(200, SWS_JS.encode("utf-8"),
                       "application/javascript; charset=utf-8",
                       {"Service-Worker-Allowed": "/"})
            return
        if self.path in ("/icon-192.png", "/icon-512.png"):
            b64 = _PWA_ICON_192 if self.path == "/icon-192.png" else _PWA_ICON_512
            if not b64:
                self._send(404, b"icon unavailable", "text/plain")
                return
            self._send(200, base64.b64decode(b64), "image/png",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if self.path in ("/", "/index.html"):""",
       "do_GET PWA 路由")

# ---------------------------------------------------------------------------
# 6) do_OPTIONS 支持预检
# ---------------------------------------------------------------------------
inject("""    def do_POST(self) -> None:""",
       """    def do_OPTIONS(self) -> None:
        self._send(204, b"", "text/plain")

    def do_POST(self) -> None:""",
       "do_OPTIONS")

out = s.replace("\n", "\r\n") if crlf else s
APP.write_bytes(out.encode("utf-8"))
print("DONE", APP, "bytes=", len(out.encode("utf-8")))
