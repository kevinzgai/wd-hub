# -*- coding: utf-8 -*-
"""
PowerService - 整机功率采集后台服务（无 GUI）

给 xiaozhi 功率屏固件供数，也保留原 power_monitor 的完整看板口径。

    py power_service.py                          # 常驻 0.0.0.0:8765
    py power_service.py --port 8766               # 换端口（调试用，避开已有实例）
    py power_service.py --once                    # 打印一份精简帧后退出
    py power_service.py --host 127.0.0.1          # 只允许本机访问

端点:
    GET /api/power     精简帧：设备用，字段短、< 1KB、history 只带 40 点
    GET /api/metrics   完整快照：原 power_monitor 口径，Web / 排查用
    GET /health        探活
    GET /              原内置网页看板（复用 power_monitor.HTML）

与桌面挂件 power_pin.py 的区别:
    · 没有 Tk 窗口、没有托盘、没有 DPI / 置顶 / 透明度那套东西；
    · 绑定 0.0.0.0 而不是 127.0.0.1 —— 板子走 WiFi 必须能访问；
    · 加了单实例互斥、文件日志、优雅退出、供设备消费的精简端点。

日志: 同目录 power-service.log（pythonw 无控制台时以它为准）
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import signal
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

try:
    from power_monitor import Monitor, HTML
except Exception as exc:
    raise SystemExit(f"需要同目录的 power_monitor.py：{exc}")

APP = "PowerService"
LOG_PATH = os.path.join(HERE, "power-service.log")
HIST_POINTS = 40  # 240px 屏的曲线宽度约 200px，40 点足够，多了只是浪费 HTTP 字节


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass  # pythonw 下 stdout 是无效句柄
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def single_instance() -> bool:
    """Windows 命名互斥体，避免登录自启 + 手动启动叠出两个采集进程。"""
    if sys.platform != "win32":
        return True
    try:
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\PowerService_SingleInstance")
        return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def _n(v, default=0.0):
    return default if v is None else v


def slim_power(s: dict) -> dict:
    """把 10KB+ 的完整快照压成设备能轻松解析的一帧。

    全部用短键名：ESP32 端按固定键取值，不递归、不遍历对象。
    history 只带 total（整机功率），CPU/GPU 分项历史屏上不画。
    """
    p = s.get("power") or {}
    cpu = s.get("cpu") or {}
    mem = s.get("memory") or {}
    gpu = s.get("gpu") or {}
    net = s.get("net") or {}
    peak = s.get("peak") or {}
    hist = [round(_n(h.get("total")), 1) for h in (s.get("history") or [])[-HIST_POINTS:]]
    return {
        "w": _n(p.get("total_w")),
        "cpu_w": _n(p.get("cpu_w")),
        "gpu_w": _n(p.get("gpu_w")),
        "max": _n(p.get("total_max_w")),
        "peak": _n(peak.get("power")),
        "cpu": round(_n(cpu.get("util")), 1),
        "mem": round(_n(mem.get("pct")), 1),
        "mg": _n(mem.get("used_gb")),
        "gpu": round(_n(gpu.get("util")), 1),
        "temp": gpu.get("temp_c"),
        "fan": gpu.get("fan_pct"),
        "up": _n(net.get("up_mbs")),
        "down": _n(net.get("down_mbs")),
        "src": 1 if p.get("cpu_source") == "measured" else 0,
        "ts": s.get("ts", ""),
        "hist": hist,
    }


class Handler(BaseHTTPRequestHandler):
    monitor: Monitor = None

    def log_message(self, *args):
        pass  # 每 2 秒一次轮询，别把日志刷爆

    def _send(self, code: int, body, ctype: str) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _json(self, obj) -> None:
        self._send(200, json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/power":
            self._json(slim_power(self.monitor.snapshot()))
        elif path in ("/api/metrics", "/api"):
            self._json(self.monitor.snapshot())
        elif path == "/health":
            self._json({"ok": True, "app": APP, "ts": datetime.now().strftime("%H:%M:%S")})
        elif path in ("/", "/index.html"):
            self._send(200, HTML, "text/html; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="整机功率采集后台服务")
    ap.add_argument("--host", default="0.0.0.0", help="监听地址，默认 0.0.0.0（板子要走 WiFi 访问）")
    ap.add_argument("--port", type=int, default=8765, help="端口，默认 8765")
    ap.add_argument("--interval", type=float, default=1.0, help="采样周期(秒)")
    ap.add_argument("--cpu-tdp", type=int, default=None, help="覆盖 CPU 持续功耗 PL1(W)")
    ap.add_argument("--base-w", type=float, default=45.0, help="主板/内存/磁盘估算功耗(W)")
    ap.add_argument("--once", action="store_true", help="打印一份精简帧后退出，不起服务")
    args = ap.parse_args()

    if not single_instance() and not args.once:
        log("已有 PowerService 实例在运行，本次退出")
        return 0

    mon = Monitor(args.cpu_tdp, args.base_w, args.interval)
    if args.once:
        import time
        g = mon.sample_gpu()
        if g:
            mon.gpu = g
        time.sleep(0.35)
        mon.sample_fast()
        print(json.dumps(slim_power(mon.snapshot()), ensure_ascii=False, indent=2))
        return 0

    mon.start()
    Handler.monitor = mon
    try:
        srv = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as exc:
        log(f"端口 {args.host}:{args.port} 绑定失败：{exc}（检查是否已有 power_monitor.py 占用 8765）")
        return 1
    srv.daemon_threads = True

    log(f"{APP} 已启动  http://{args.host}:{args.port}/api/power")
    log(f"硬件: {mon.cpu_model} | nvidia-smi: {'可用' if mon.has_nvidia else '不可用'} | "
        f"CPU PL1 {mon.pl1:.0f}W / PL2 {mon.pl2:.0f}W | 采样 {args.interval}s")

    def on_signal(_signum, _frame):
        # shutdown() 必须在不同于 serve_forever() 的线程里调，否则死锁。
        threading.Thread(target=srv.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, on_signal)
        except (ValueError, OSError):
            pass

    try:
        srv.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        log("已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
