# -*- coding: utf-8 -*-
"""把 device-screen.html 的通信从 BLE scheme 改为网络（SSE + fetch）。幂等。

- 下行：EventSource 连 /api/phone/stream，onmessage → onFrame()
- 上行：wbboard://ble-send?json=... 改为 fetch POST /api/phone/uplink
- 页面改由服务端 /device-screen 托管，手机浏览器直接打开即可。
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = os.path.join(ROOT, "client", "android", "app", "src", "main",
                    "assets", "device-screen.html")

with io.open(PAGE, "rb") as f:
    raw = f.read()
CRLF = raw.count(b"\r\n") > raw.count(b"\n") // 2
text = raw.decode("utf-8")
NL = "\r\n" if CRLF else "\n"
print("source: %s (%s)" % (PAGE, "CRLF" if CRLF else "LF"))


def norm(s):
    return s.replace("\r\n", "\n").replace("\n", NL) if CRLF else s


def sub(old, new, label, count=1):
    global text
    old, new = norm(old), norm(new)
    n = text.count(old)
    if n != count:
        print("FAIL [%s]: expected %d, got %d" % (label, count, n))
        sys.exit(1)
    text = text.replace(old, new)
    print("ok [%s]" % label)


# 标题
if "<title>WORKBUDDY 蓝牙屏</title>" in text:
    sub("<title>WORKBUDDY 蓝牙屏</title>",
        "<title>WORKBUDDY 网络屏</title>", "title")

# 通信层：cmd() → fetch + EventSource
old = '''  // 通过 wbboard:// scheme 与 Java 通信（与 setup.html 一致的模式）
  function cmd(path) { location.href = 'wbboard://' + path; }
  function setLog(msg){ document.getElementById('log').textContent = msg; }
'''
new = '''  // 网络通道：上行走 HTTP POST（同源 /api/phone/uplink），下行走 SSE。
  // 手机浏览器直接打开 http://<主机IP>:8080/device-screen 即可，无需蓝牙/apk。
  function uplink(obj){
    fetch('/api/phone/uplink', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify(obj)
    }).then(function(r){ return r.json(); })
      .catch(function(e){ setLog('上行失败: ' + e.message); });
  }
  function setLog(msg){ document.getElementById('log').textContent = msg; }

  // 下行 SSE：主机推来的帧直接喂给 onFrame()
  function connectStream(){
    try {
      var es = new EventSource('/api/phone/stream');
      es.onmessage = function(e){ onFrame(e.data); };
      es.onerror = function(){ setConn(false, ''); setLog('链路断开，自动重连中…'); };
    } catch(e){ setLog('SSE 不可用: ' + e.message); }
  }
'''
if "function cmd(path)" in text:
    sub(old, new, "transport layer")

# setConn 里 SSE 连上时给个日志
old = "    if (on) setLog('主机已连接 ' + (addr||''))\n"
new = "    if (on) setLog('主机已连接（网络）')\n"
if old in text:
    sub(old, new, "setConn log")

# 上行调用：ble-send?json=... → uplink({...})
old = '''    cmd('ble-send?json=' + encodeURIComponent(JSON.stringify({
      type:'ask_answer', id:ask.id, index:idx, mask:mask
    })));'''
new = '''    uplink({ type:'ask_answer', id:ask.id, index:idx, mask:mask });'''
if "cmd('ble-send?json=' + encodeURIComponent(JSON.stringify({\n      type:'ask_answer'" in text:
    sub(old, new, "submitAsk uplink")

old = '''    cmd('ble-send?json=' + encodeURIComponent(JSON.stringify({
      type:'key', key:'skip', approval_id:ask.id
    })));'''
new = '''    uplink({ type:'key', key:'skip', approval_id:ask.id });'''
if "cmd('ble-send?json=' + encodeURIComponent(JSON.stringify({\n      type:'key', key:'skip'" in text:
    sub(old, new, "skipAsk uplink")

old = '''    cmd('ble-send?json=' + encodeURIComponent(JSON.stringify({
      type:'key', key:key, approval_id:ask.id
    })));'''
new = '''    uplink({ type:'key', key:key, approval_id:ask.id });'''
if "cmd('ble-send?json=' + encodeURIComponent(JSON.stringify({\n      type:'key', key:key" in text:
    sub(old, new, "approval uplink")

# cfg 的 ble-ack 上行
old = "    else if (o.type === 'cfg'){ cmd('ble-ack?text=OK_CFG:100'); }"
new = "    else if (o.type === 'cfg'){ uplink({type:'ack', text:'OK_CFG:100'}); }"
if old in text:
    sub(old, new, "cfg ack uplink")

# 底部：启动 SSE（在脚本末尾、</script> 之前）
old = "</script>\n</body>"
new = '''  // 启动网络下行流（页面加载即连；服务端下发 hello 帧会置连接状态）
  setLog('连接主机…');
  connectStream();
</script>
</body>'''
if old in text:
    sub(old, new, "start stream")

# 兜底：确认没有遗留 ble-send / cmd(
leftovers = [l for l in text.splitlines() if "cmd('ble-" in l or "ble-send?" in l]
if leftovers:
    print("WARN remaining BLE scheme calls:")
    for l in leftovers:
        print("  " + l.strip())

with io.open(PAGE, "wb") as f:
    f.write(text.encode("utf-8"))
print("DONE: %s patched" % PAGE)
