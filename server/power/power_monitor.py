# -*- coding: utf-8 -*-
# Windows 下用: py power_monitor.py   (不要加 shebang，py 启动器会误选 PATH 里的 python3)
"""
Power & Resource Monitor - 本机功率 / 资源占用实时看板

用法:
    py power_monitor.py                 # 启动本地看板并自动打开浏览器
    py power_monitor.py --no-browser    # 只起服务，不弹浏览器
    py power_monitor.py --once          # 终端打印一次快照后退出
    py power_monitor.py --cli           # 终端每 2 秒刷新，不起服务
    py power_monitor.py --port 9000 --cpu-tdp 125 --base-w 45

功率数据来源（关键，别把估算当实测）:
    实测  NVIDIA GPU 功率      -> nvidia-smi (power.draw / power.limit)
    实测  CPU 封装功率          -> LibreHardwareMonitor WMI (需自行安装并开启 WMI)
    实测  电池放电功率          -> root\\WMI BatteryStatus.DischargeRate (笔记本)
    估算  CPU 功率              -> 空闲功耗 + (PL1 - 空闲功耗) * 利用率^1.3
    估算  主板/内存/磁盘/风扇    -> 固定基础功耗，默认 45W
    估算  整机功率              -> CPU(估算) + GPU(实测) + 基础功耗

依赖: psutil (py -m pip install psutil)，其余均为标准库。
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import psutil
except ImportError:
    sys.exit("缺少 psutil，先跑: py -m pip install psutil")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

IS_WIN = sys.platform == "win32"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0

GPU_FIELDS = (
    "name,utilization.gpu,utilization.memory,power.draw,power.limit,"
    "temperature.gpu,memory.used,memory.total,fan.speed"
)

# (匹配 CPU 名称的正则, 持续功耗 PL1(W), 短时峰值 PL2(W))
TDP_HINTS = [
    (r"14900|13900", 125, 253),
    (r"12900|11900", 125, 241),
    (r"i9-", 125, 250),
    (r"i7-", 65, 219),
    (r"i5-", 65, 181),
    (r"i3-", 60, 110),
    (r"Ryzen 9", 105, 162),
    (r"Ryzen 7", 65, 105),
    (r"Ryzen 5", 65, 88),
    (r"Apple M[1-9]", 20, 40),
]

WMI_PS = r"""
$out = [ordered]@{ cpu_power = $null; cpu_temp = $null; battery_mw = $null; battery = $null }
try {
  $s = @(Get-CimInstance -Namespace root\LibreHardwareMonitor -ClassName Sensor -ErrorAction Stop)
  $p = $s | Where-Object { $_.SensorType -eq 'Power' -and $_.Name -match 'Package|CPU' } | Select-Object -First 1
  if ($p) { $out.cpu_power = [double]$p.Value }
  $t = $s | Where-Object { $_.SensorType -eq 'Temperature' -and $_.Name -match 'Package|CPU' } | Select-Object -First 1
  if ($t) { $out.cpu_temp = [double]$t.Value }
} catch {}
try {
  $b = Get-CimInstance -Namespace root\WMI -ClassName BatteryStatus -ErrorAction Stop | Select-Object -First 1
  if ($b) {
    $out.battery_mw = [double]$b.DischargeRate
    $out.battery = @($b.Charging, $b.Discharging)
  }
} catch {}
$out | ConvertTo-Json -Compress
"""

# 子进程探测：磁盘分区 + swap。psutil 这两个接口在本机极慢（5.5s / 6s）且 C 层持 GIL，
# 只能在独立进程里跑，否则会把采样线程和界面一起卡住。
PROBE_CODE = """
import json, psutil
out = {"parts": [], "swap": 0.0}
try:
    for p in psutil.disk_partitions(all=False):
        if "cdrom" in p.opts or not p.fstype:
            continue
        try:
            u = psutil.disk_usage(p.mountpoint)
            out["parts"].append({"mount": p.mountpoint,
                                 "total_gb": round(u.total / 2**30, 1),
                                 "used_gb": round(u.used / 2**30, 1),
                                 "pct": u.percent})
        except Exception:
            pass
except Exception:
    pass
try:
    out["swap"] = psutil.swap_memory().percent
except Exception:
    pass
print(json.dumps(out))
"""


def run_cmd(args: list[str], timeout: float = 3.0) -> str:
    try:
        r = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def cpu_name() -> str:
    if IS_WIN:
        try:
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            )
            with k:
                return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    if sys.platform == "darwin":
        return run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor()
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "Unknown CPU"


def guess_tdp(name: str, logical_cores: int) -> tuple[int, int]:
    for pat, pl1, pl2 in TDP_HINTS:
        if re.search(pat, name, re.I):
            return pl1, pl2
    if logical_cores <= 4:
        return 35, 65
    if logical_cores <= 8:
        return 65, 125
    return 105, 180


def estimate_cpu_power(util_pct: float, pl1: float, pl2: float) -> tuple[float, float]:
    """返回 (估算当前功率, 该利用率下的短时峰值上限)"""
    idle = max(6.0, pl1 * 0.10)
    u = max(0.0, min(100.0, util_pct)) / 100.0
    now = idle + (pl1 - idle) * (u ** 1.3)
    peak = idle + (pl2 - idle) * (u ** 1.3)
    return round(now, 1), round(peak, 1)


class Monitor:
    def __init__(self, cpu_tdp: int | None, base_w: float, interval: float):
        name = cpu_name()
        cores = psutil.cpu_count(logical=True) or 1
        pl1, pl2 = guess_tdp(name, cores)
        self.pl1 = float(cpu_tdp or pl1)
        self.pl2 = float(pl2 if not cpu_tdp else cpu_tdp * 2.0)
        self.base_w = base_w
        self.interval = interval
        self.cpu_model = name
        self.cores_logical = cores
        self.cores_physical = psutil.cpu_count(logical=False) or cores
        self.os_info = f"{platform.system()} {platform.release()}"
        self.start_ts = time.time()

        # 只用 PATH 检测，避免构造期真的起一次 nvidia-smi（并发时会卡到超时）
        self.has_nvidia = shutil.which("nvidia-smi") is not None
        self.gpu = None
        self.wmi = {"cpu_power": None, "cpu_temp": None, "battery_mw": None, "battery": None}
        self.wmi_alive = True
        self.wmi_fail = 0
        self.cpu_source = "estimate"

        self._prev_net = psutil.net_io_counters()
        self._prev_disk = psutil.disk_io_counters()
        self._prev_t = time.time()
        self._lock = threading.Lock()
        self.state = {}
        self.history: list[dict] = []
        self.peak = {"power": 0.0, "cpu": 0.0, "gpu": 0.0, "gpu_w": 0.0}

        # 磁盘分区枚举在部分机器上单次可达 5 秒以上，绝不能放在 1 秒采样循环里，
        # 否则采样线程会被彻底拖死（看板曲线不刷新、GPU 数据停留在上一帧）。
        self._parts_cache: list[dict] = []
        self._swap_pct = 0.0
        self._parts_lock = threading.Lock()
        self._parts_ready = threading.Event()
        threading.Thread(target=self._probe_loop, daemon=True).start()

        self.sample_fast()  # 建立首份快照

    def _probe_loop(self) -> None:
        """磁盘分区与 swap 交给子进程探测。

        psutil.disk_partitions() 在本机要 5.5 秒、swap_memory() 的 C 层会长时间
        持有 GIL，放在本进程里无论同步还是异步都会把界面拖住，只能丢到子进程。
        """
        while True:
            txt = run_cmd([sys.executable, "-c", PROBE_CODE], timeout=45.0)
            try:
                data = json.loads(txt) if txt else None
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                with self._parts_lock:
                    self._parts_cache = data.get("parts") or []
                    self._swap_pct = data.get("swap") or 0.0
                self._parts_ready.set()
            time.sleep(60.0)

    # ---------- 采集 ----------
    def sample_gpu(self):
        if not self.has_nvidia:
            return None
        txt = run_cmd(["nvidia-smi", f"--query-gpu={GPU_FIELDS}", "--format=csv,noheader,nounits"])
        if not txt:
            return None
        parts = [p.strip() for p in txt.splitlines()[0].split(",")]
        if len(parts) < 9:
            return None

        def num(i, default=0.0):
            try:
                return float(parts[i])
            except (ValueError, IndexError):
                return default

        return {
            "name": parts[0],
            "util": num(1),
            "mem_util": num(2),
            "power_w": num(3),
            "power_limit_w": num(4),
            "temp_c": num(5),
            "mem_used_mb": num(6),
            "mem_total_mb": num(7),
            "fan_pct": num(8),
            "source": "measured",
        }

    def sample_wmi(self):
        if not IS_WIN or not self.wmi_alive:
            return
        txt = run_cmd(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WMI_PS], timeout=4.0)
        try:
            data = json.loads(txt) if txt else {}
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        # WMI_PS 总会回一个带 null 的字典，必须按「有没有有效读数」判断
        useful = any(data.get(k) is not None for k in ("cpu_power", "cpu_temp", "battery_mw"))
        self.wmi_fail = 0 if useful else self.wmi_fail + 1
        if self.wmi_fail >= 2:
            self.wmi_alive = False  # 没装 LHM / 无电池就不再反复启动 PowerShell
        self.wmi = {
            "cpu_power": data.get("cpu_power"),
            "cpu_temp": data.get("cpu_temp"),
            "battery_mw": data.get("battery_mw"),
            "battery": data.get("battery"),
        }

    def sample_fast(self):
        now = time.time()
        dt = max(0.05, now - self._prev_t)

        net = psutil.net_io_counters()
        disk = psutil.disk_io_counters()
        net_up = (net.bytes_sent - self._prev_net.bytes_sent) / dt / 1024 / 1024
        net_down = (net.bytes_recv - self._prev_net.bytes_recv) / dt / 1024 / 1024
        disk_r = ((disk.read_bytes - self._prev_disk.read_bytes) / dt / 1024 / 1024) if disk and self._prev_disk else 0.0
        disk_w = ((disk.write_bytes - self._prev_disk.write_bytes) / dt / 1024 / 1024) if disk and self._prev_disk else 0.0
        self._prev_net, self._prev_disk, self._prev_t = net, disk, now

        cpu = psutil.cpu_percent(interval=None)
        per_core = psutil.cpu_percent(interval=None, percpu=True)
        freq = psutil.cpu_freq()
        mem = psutil.virtual_memory()

        with self._parts_lock:
            parts = list(self._parts_cache)
            swap_pct = self._swap_pct

        gpu = self.gpu
        cpu_est, cpu_peak_cap = estimate_cpu_power(cpu, self.pl1, self.pl2)
        measured_cpu = self.wmi.get("cpu_power")
        if isinstance(measured_cpu, (int, float)) and measured_cpu > 0:
            cpu_w, self.cpu_source, cpu_peak_cap = float(measured_cpu), "measured", float(measured_cpu)
        else:
            cpu_w, self.cpu_source = cpu_est, "estimate"

        if gpu and gpu.get("power_w", 0) > 0:
            gpu_w, gpu_source = gpu["power_w"], "measured"
        elif gpu:
            gpu_w = round(gpu["power_limit_w"] * 0.08 + gpu["power_limit_w"] * 0.92 * gpu["util"] / 100, 1)
            gpu_source = "estimate"
        else:
            gpu_w, gpu_source = 0.0, "none"

        total = round(cpu_w + gpu_w + self.base_w, 1)
        total_max = round(self.pl2 + (gpu["power_limit_w"] if gpu else 0) + self.base_w, 1)

        st = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "uptime_s": int(now - self.start_ts),
            "cpu": {
                "model": self.cpu_model, "util": cpu, "per_core": per_core,
                "freq_mhz": round(freq.current, 0) if freq else None,
                "cores_physical": self.cores_physical, "cores_logical": self.cores_logical,
                "temp_c": self.wmi.get("cpu_temp"),
                "power_w": round(cpu_w, 1), "power_source": self.cpu_source,
                "power_cap_w": round(cpu_peak_cap, 1), "pl1_w": self.pl1, "pl2_w": self.pl2,
            },
            "memory": {
                "pct": mem.percent, "used_gb": round(mem.used / 2**30, 2),
                "total_gb": round(mem.total / 2**30, 2), "swap_pct": swap_pct,
            },
            "gpu": gpu or {"name": "未检测到 NVIDIA GPU", "source": "none"},
            "gpu_w": gpu_w, "gpu_power_source": gpu_source,
            "disk": {"parts": parts, "read_mbs": round(disk_r, 2), "write_mbs": round(disk_w, 2)},
            "net": {"up_mbs": round(max(0.0, net_up), 2), "down_mbs": round(max(0.0, net_down), 2)},
            "power": {
                "total_w": total, "total_max_w": total_max,
                "cpu_w": round(cpu_w, 1), "gpu_w": round(gpu_w, 1), "base_w": self.base_w,
                "cpu_source": self.cpu_source, "gpu_source": gpu_source,
                "battery_mw": self.wmi.get("battery_mw"),
            },
            "meta": {
                "os": self.os_info, "lhm": bool(self.wmi.get("cpu_power")),
                "nvidia_smi": self.has_nvidia, "py": platform.python_version(),
            },
        }

        self.peak["power"] = max(self.peak["power"], total)
        self.peak["cpu"] = max(self.peak["cpu"], cpu)
        self.peak["gpu"] = max(self.peak["gpu"], gpu["util"] if gpu else 0)
        self.peak["gpu_w"] = max(self.peak["gpu_w"], gpu_w)
        st["peak"] = {k: round(v, 1) for k, v in self.peak.items()}

        with self._lock:
            self.state = st
            self.history.append({"t": st["ts"], "total": total, "cpu": round(cpu_w, 1), "gpu": round(gpu_w, 1)})
            self.history = self.history[-120:]

    def snapshot(self) -> dict:
        with self._lock:
            s = dict(self.state)
            s["history"] = list(self.history)
        return s

    # ---------- 后台线程 ----------
    def start(self):
        def fast_loop():
            while True:
                time.sleep(self.interval)
                try:
                    self.sample_fast()
                except Exception as e:  # 单个传感器异常不能拖垮采集
                    print(f"[warn] fast sample: {e}", file=sys.stderr)

        def gpu_loop():
            while True:
                try:
                    g = self.sample_gpu()
                    if g:
                        self.gpu = g
                except Exception as e:
                    print(f"[warn] gpu sample: {e}", file=sys.stderr)
                time.sleep(2.0)

        def wmi_loop():
            while self.wmi_alive:
                self.sample_wmi()
                time.sleep(5.0)

        for fn in (fast_loop, gpu_loop, wmi_loop):
            threading.Thread(target=fn, daemon=True).start()

    # ---------- 终端输出 ----------
    def print_once(self):
        s = self.snapshot()
        c, m, p, g = s["cpu"], s["memory"], s["power"], s["gpu"]
        tag = lambda x: "实测" if x == "measured" else ("估算" if x == "estimate" else "无")
        print(f"\n  本机功率 / 资源占用   {s['ts']}   (运行 {s['uptime_s']}s)")
        print(f"  {'-' * 62}")
        print(f"  整机功率   {p['total_w']:>7.1f} W   [估算合计]   理论峰值上限 {p['total_max_w']:.0f} W")
        print(f"    ├ CPU    {p['cpu_w']:>7.1f} W   [{tag(p['cpu_source'])}]  {c['model']}")
        print(f"    ├ GPU    {p['gpu_w']:>7.1f} W   [{tag(p['gpu_source'])}]  {g.get('name','-')}")
        print(f"    └ 主板/内存/磁盘/风扇 {p['base_w']:>4.0f} W   [估算固定值]")
        print(f"  {'-' * 62}")
        print(f"  CPU  {c['util']:>5.1f}%   {c['cores_physical']}核/{c['cores_logical']}线程   "
              f"{c['freq_mhz'] or 0:.0f} MHz   温度 {c['temp_c'] if c['temp_c'] is not None else 'N/A'}")
        print(f"  内存 {m['pct']:>5.1f}%   {m['used_gb']:.1f} / {m['total_gb']:.1f} GB")
        if g.get("source") == "measured":
            print(f"  GPU  {g['util']:>5.1f}%   显存 {g['mem_used_mb']/1024:.1f}/{g['mem_total_mb']/1024:.1f} GB   "
                  f"{g['temp_c']:.0f}°C   风扇 {g['fan_pct']:.0f}%   "
                  f"功率 {g['power_w']:.1f}/{g['power_limit_w']:.0f} W")
        print(f"  磁盘 读 {s['disk']['read_mbs']:.2f} MB/s  写 {s['disk']['write_mbs']:.2f} MB/s   "
              f"|  网络 ↑{s['net']['up_mbs']:.2f} ↓{s['net']['down_mbs']:.2f} MB/s")
        print(f"  峰值 功率 {s['peak']['power']:.1f} W  CPU {s['peak']['cpu']:.1f}%  GPU {s['peak']['gpu']:.1f}%")
        print(f"  {'-' * 62}")
        print(f"  实测来源: nvidia-smi={'有' if s['meta']['nvidia_smi'] else '无'}  "
              f"LibreHardwareMonitor={'有' if s['meta']['lhm'] else '无'}")
        if not s["meta"]["lhm"]:
            print("  提示: 想看 CPU 真实功率，装 LibreHardwareMonitor 并开启 WMI，程序会自动切换为实测值。")


HTML = r"""
<!doctype html>
<html lang="zh-CN" data-led="amber">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#08080a">
<title>本机功率 · POWER MONITOR</title>
<script>
/* 配色在渲染前定好，避免闪色。优先级：手动选择(localStorage) > 默认琥珀。 */
(function(){
  var t='amber';
  try{ t=localStorage.getItem('pw-led')||'amber'; }catch(e){}
  if(['amber','green','red'].indexOf(t)<0) t='amber';
  document.documentElement.setAttribute('data-led',t);
})();
</script>
<style>
  :root{
    --led:#ffb000;                /* 点亮段颜色（琥珀） */
    --led-soft:#ffcf5c;
    --ghost:rgba(255,176,0,.12);  /* 未点亮段鬼影 */
    --bg:#08080a; --panel:#141412; --panel2:#191914;
    --line:#2b2a22; --dim:#6b6353; --txt:#cfc4a6;
    --green:#39ff6e; --amber2:#ffb000; --red:#ff4436;
  }
  html[data-led="green"]{ --led:#3dff77; --led-soft:#a8ffc4; --ghost:rgba(61,255,119,.12);
    --txt:#c2d4c2; --dim:#5d7a63; --line:#1f3325; --panel:#101610; --panel2:#151d15; }
  html[data-led="red"]{ --led:#ff4436; --led-soft:#ffb3ac; --ghost:rgba(255,68,54,.12);
    --txt:#d8c2bf; --dim:#7a5a56; --line:#33201d; --panel:#171010; --panel2:#1d1512; }
  *{box-sizing:border-box}
  html{overscroll-behavior-y:contain}   /* 接管浏览器原生下拉，用自己的刷新指示器 */
  body{margin:0;background:
        radial-gradient(1200px 500px at 50% -10%, color-mix(in srgb,var(--led) 5%,transparent), transparent 60%),
        var(--bg);
       color:var(--txt);font:13px/1.5 ui-monospace,Consolas,"Courier New","Segoe UI",monospace;
       -webkit-font-smoothing:antialiased;min-height:100vh}
  /* 扫描线 + 暗角：CRT 氛围（已减淡，不糊字） */
  body::after{content:"";position:fixed;inset:0;pointer-events:none;z-index:99;
    background:repeating-linear-gradient(0deg, rgba(0,0,0,.12) 0 1px, transparent 1px 4px)}
  body::before{content:"";position:fixed;inset:0;pointer-events:none;z-index:98;
    background:radial-gradient(120% 90% at 50% 40%, transparent 55%, rgba(0,0,0,.5) 100%)}
  .wrap{max-width:1020px;margin:0 auto;padding:22px 16px calc(46px + env(safe-area-inset-bottom))}
  header{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:14px}
  h1{font-size:15px;letter-spacing:4px;margin:0;color:var(--led);
     text-shadow:0 0 5px color-mix(in srgb,var(--led) 55%,transparent);font-weight:700}
  h1 .star{color:var(--dim);text-shadow:none}
  .spacer{flex:1}
  .sw{display:flex;gap:6px}
  .sw button{font:inherit;font-size:10px;letter-spacing:2px;padding:4px 10px;border-radius:4px;
    border:1px solid var(--line);background:var(--panel);color:var(--dim);cursor:pointer;touch-action:manipulation}
  .sw button.on{color:var(--led);border-color:var(--led);box-shadow:0 0 8px color-mix(in srgb,var(--led) 35%,transparent)}
  .stamp{font-size:11px;color:var(--dim);letter-spacing:1px;text-align:right;font-variant-numeric:tabular-nums}
  .sub{font-size:11px;color:var(--dim);letter-spacing:1px;margin:-8px 0 12px}
  /* 面板（仪表面板边框） */
  .panel{border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:14px;
    background:linear-gradient(180deg,var(--panel2),var(--panel));
    box-shadow:inset 0 1px 0 rgba(255,255,255,.04), inset 0 0 30px rgba(0,0,0,.55), 0 4px 16px rgba(0,0,0,.5)}
  .eyebrow{font-size:10px;letter-spacing:3px;color:var(--dim);margin-bottom:10px;text-transform:uppercase}
  /* 主显示区：七段 + 说明 */
  .main{display:flex;gap:18px;align-items:flex-end;flex-wrap:wrap}
  .big-wrap{flex:0 0 auto}
  .big-seg svg{display:block;filter:drop-shadow(0 0 4px color-mix(in srgb,var(--led) 45%,transparent))}
  .side{display:flex;gap:14px;margin-left:auto;flex-wrap:wrap}
  .mini{text-align:center}
  .mini .lb{font-size:9px;letter-spacing:2px;color:var(--dim);margin-top:4px}
  .mini svg{display:block;filter:drop-shadow(0 0 3px color-mix(in srgb,var(--led) 35%,transparent))}
  .wmark{font-size:11px;color:var(--dim);letter-spacing:2px;margin-top:14px}
  .wmark b{color:var(--txt);font-weight:400}
  /* LED 电平条 */
  .bars{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px 26px}
  .bar .top{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:6px}
  .bar .name{font-size:10px;letter-spacing:2px;color:var(--dim)}
  .bar .name b{color:var(--txt);font-weight:400}
  .bar .name .pill{font-size:9px;padding:1px 6px;margin-left:6px;border:1px solid var(--line);
    border-radius:99px;color:var(--dim);vertical-align:1px}
  .bar .name .pill.meas{color:var(--green);border-color:color-mix(in srgb,var(--green) 40%,transparent)}
  .bar .v{color:var(--led);font-size:13px;font-variant-numeric:tabular-nums}
  .lbar{display:flex;gap:3px;height:14px}
  .lbar i{flex:1;border-radius:1px;background:color-mix(in srgb,var(--led) 8%, #000);
    box-shadow:inset 0 0 2px rgba(0,0,0,.8)}
  .bar .sub{font-size:10px;color:var(--dim);margin-top:5px;letter-spacing:1px;font-variant-numeric:tabular-nums}
  /* 点阵历史图 */
  canvas{display:block;width:100%;height:120px}
  /* 明细 KV */
  .kv{display:flex;justify-content:space-between;gap:10px;padding:7px 0;border-bottom:1px dashed var(--line);font-size:12px}
  .kv:last-child{border-bottom:0}
  .kv span:first-child{color:var(--dim);letter-spacing:1px}
  .kv span:last-child{color:var(--led);font-variant-numeric:tabular-nums;text-align:right;max-width:64%}
  .split{display:grid;grid-template-columns:1fr 1fr;gap:0 30px}
  .cores{display:flex;flex-wrap:wrap;gap:4px;margin-top:14px}
  .core{width:12px;height:12px;border-radius:2px;background:color-mix(in srgb,var(--led) 8%,#000);
    box-shadow:inset 0 0 2px rgba(0,0,0,.8)}
  .foot{font-size:10px;color:var(--dim);letter-spacing:1px;margin-top:10px;line-height:1.8}
  #backBtn{font:inherit;font-size:10px;letter-spacing:2px;padding:4px 10px;border-radius:4px;
    border:1px solid var(--line);background:var(--panel);color:var(--dim);cursor:pointer;touch-action:manipulation}
  .blink{animation:blink 1.6s steps(2) infinite;color:var(--led)}
  @keyframes blink{50%{opacity:.25}}
  /* 数据口径页 */
  .note{font-size:12px;line-height:2;color:var(--txt)}
  .note h3{font-size:13px;color:var(--led);margin:20px 0 6px;letter-spacing:1px;font-weight:400}
  .note code{background:var(--panel2);padding:2px 6px;border-radius:4px;font-size:11px;color:var(--led)}
  .tagline{display:inline-block;padding:1px 8px;border-radius:99px;font-size:10px;
    border:1px solid color-mix(in srgb,var(--green) 45%,transparent);color:var(--green)}
  .tagline.est{border-color:color-mix(in srgb,var(--amber2) 45%,transparent);color:var(--amber2)}
  /* ---- 下拉刷新指示器 ---- */
  #ptr{position:fixed;left:50%;top:0;transform:translate(-50%,-46px);width:36px;height:36px;margin-top:8px;
       border-radius:50%;background:var(--panel);border:1px solid var(--line);
       box-shadow:0 3px 10px rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center;
       z-index:60;transition:transform .18s ease, border-color .15s, color .15s;
       color:var(--dim);font-size:15px;pointer-events:none}
  #ptr.ready{color:var(--led);border-color:var(--led)}
  #ptr.spin{transition:none}
  #ptr span{display:inline-block}
  #ptr.spin span{animation:ptrspin .7s linear infinite;color:var(--led)}
  @keyframes ptrspin{to{transform:rotate(360deg)}}
  .hide{display:none}
  /* ---- 移动端 ---- */
  @media(max-width:760px){
    .wrap{padding:14px 10px calc(36px + env(safe-area-inset-bottom))}
    header{gap:8px}
    .sub{margin:-6px 0 10px}
    .main{gap:10px}
    .side{margin-left:0;width:100%;justify-content:space-between}
    .bars{grid-template-columns:1fr}
    .split{grid-template-columns:1fr}
    .big-seg svg{width:100%;max-width:340px;height:auto}
    .big-wrap{max-width:100%}
    .wmark{letter-spacing:1px;overflow-wrap:anywhere}
    .stamp{text-align:left;width:100%}
  }
  /* ---- 手机横屏：尽量一屏多看 ---- */
  @media(max-width:760px) and (orientation:landscape){
    .wrap{padding:8px 14px calc(12px + env(safe-area-inset-bottom))}
    header{margin-bottom:8px;gap:8px}
    h1{font-size:13px}
    .sub{display:none}
    .panel{padding:8px 12px;margin-bottom:8px}
    .eyebrow{margin-bottom:6px}
    .main{gap:14px;flex-wrap:nowrap;align-items:center}
    .big-seg svg{max-width:200px;height:auto}
    .wmark{margin-top:6px;font-size:10px}
    .side{margin-left:auto}
    .mini svg{max-width:64px;height:auto}
    canvas{height:88px}
    .bars{grid-template-columns:1fr 1fr;gap:8px 20px}
    .lbar{height:10px}
    .bar .sub{margin-top:3px}
    .split{grid-template-columns:1fr 1fr;gap:0 26px}
    .kv{padding:4px 0;font-size:11px}
    .cores{margin-top:8px}
    .core{width:9px;height:9px}
  }
</style>
</head>
<body>
<div id="ptr"><span id="ptrArrow">↓</span></div>
<div class="wrap">
  <header>
    <h1><span class="star">▌▌</span> POWER MONITOR</h1>
    <span class="blink">●</span>
    <div class="spacer"></div>
    <div class="sw" id="sw">
      <button data-c="amber" class="on">AMBER</button>
      <button data-c="green">GREEN</button>
      <button data-c="red">RED</button>
    </div>
    <div class="sw" id="tabs">
      <button data-p="dash" class="on">看板</button>
      <button data-p="about">口径</button>
    </div>
    <div class="stamp" id="stamp">—</div>
  </header>
  <div class="sub" id="machine">正在读取硬件信息…</div>

  <div id="dash">
    <!-- 主显示：七段数码管 -->
    <div class="panel">
      <div class="eyebrow">TOTAL POWER · ESTIMATED</div>
      <div class="main">
        <div class="big-wrap">
          <div class="big-seg" id="segTotal"></div>
          <div class="wmark">WATTS · 整机功率（估算合计） · <b id="peakNote">—</b></div>
        </div>
        <div class="side">
          <div class="mini"><div id="segCpu"></div><div class="lb">CPU W</div></div>
          <div class="mini"><div id="segGpu"></div><div class="lb">GPU W</div></div>
          <div class="mini"><div id="segTemp"></div><div class="lb">GPU °C</div></div>
        </div>
      </div>
    </div>

    <!-- 历史曲线：点阵柱状 -->
    <div class="panel">
      <div class="eyebrow">HISTORY · 整机功率 · LAST 120 SAMPLES</div>
      <canvas id="hc"></canvas>
    </div>

    <!-- LED 电平条 -->
    <div class="panel">
      <div class="eyebrow">POWER / LOAD METERS</div>
      <div class="bars">
        <div class="bar"><div class="top"><span class="name">CPU <b>POWER</b><span class="pill" id="pillCpu"></span></span><span class="v" id="vCpuW">--</span></div><div class="lbar" id="bCpuW"></div><div class="sub" id="sCpuW">--</div></div>
        <div class="bar"><div class="top"><span class="name">GPU <b>POWER</b><span class="pill" id="pillGpu"></span></span><span class="v" id="vGpuW">--</span></div><div class="lbar" id="bGpuW"></div><div class="sub" id="sGpuW">--</div></div>
        <div class="bar"><div class="top"><span class="name">CPU <b>LOAD</b></span><span class="v" id="vCpu">--</span></div><div class="lbar" id="bCpu"></div><div class="sub" id="sCpu">--</div></div>
        <div class="bar"><div class="top"><span class="name">MEMORY <b>USED</b></span><span class="v" id="vMem">--</span></div><div class="lbar" id="bMem"></div><div class="sub" id="sMem">--</div></div>
        <div class="bar"><div class="top"><span class="name">GPU <b>LOAD</b></span><span class="v" id="vGpu">--</span></div><div class="lbar" id="bGpu"></div><div class="sub" id="sGpu">--</div></div>
        <div class="bar"><div class="top"><span class="name">VRAM <b>USED</b></span><span class="v" id="vVram">--</span></div><div class="lbar" id="bVram"></div><div class="sub" id="sVram">--</div></div>
      </div>
    </div>

    <!-- 明细 -->
    <div class="panel">
      <div class="eyebrow">DETAILS · 硬件与明细</div>
      <div class="split">
        <div id="kvL"></div>
        <div id="kvR"></div>
      </div>
      <div class="cores" id="cores"></div>
      <div class="foot">CPU 功率 = 空闲 + (PL1 − 空闲) × 利用率^1.3（估算模型，可 --cpu-tdp 覆盖） · 基础功耗固定 45W（--base-w） · GPU 为 nvidia-smi 实测 · 数据只在本机流转</div>
    </div>
  </div>

  <div id="about" class="hide">
    <div class="panel">
      <div class="eyebrow">哪些是实测，哪些是估算</div>
      <div class="note">
        <h3><span class="tagline">实测</span> GPU 功率</h3>
        通过 <code>nvidia-smi</code> 读取 <code>power.draw</code> 与 <code>power.limit</code>，
        这是显卡传感器的真实读数，仅适用于 NVIDIA 独显。当前显卡读数见实时看板。

        <h3><span class="tagline">实测</span> CPU 封装功率（需额外装驱动层）</h3>
        Windows 默认不向用户态暴露 CPU 功耗寄存器。安装
        <code>LibreHardwareMonitor</code> 并勾选 Options → WMI / Remote Web Server 后，
        程序会自动从 <code>root\LibreHardwareMonitor</code> 读取 <code>CPU Package</code> 功率并切换为实测。
        未安装时，本项降级为估算。

        <h3><span class="tagline">实测</span> 电池放电功率（笔记本）</h3>
        从 <code>root\WMI\BatteryStatus.DischargeRate</code> 读取，单位 mW。台式机无电池，此为空。

        <h3><span class="tagline est">估算</span> CPU 功率</h3>
        模型：<code>P = 空闲功耗 + (PL1 − 空闲功耗) × 利用率^1.3</code>。
        空闲功耗取 PL1 的 10%，指数 1.3 用来近似「电压随频率上升」带来的超线性功耗。
        PL1/PL2 由 CPU 型号推断，可用 <code>--cpu-tdp</code> 覆盖。它是趋势参考，不是电表读数。

        <h3><span class="tagline est">估算</span> 主板 / 内存 / 磁盘 / 风扇</h3>
        固定值，默认 45W，用 <code>--base-w</code> 覆盖。这类部件没有统一读数接口。

        <h3>整机功率怎么来的</h3>
        <code>整机 = CPU + GPU + 基础功耗</code>。只要 CPU 项是估算，整机就带估算成分，
        不要把顶部大数字当成功耗计的读数。看趋势、看相对变化、看 GPU 实测值更靠谱。
      </div>
      <div class="foot">
        采集周期 1 秒 · GPU 2 秒 · WMI 5 秒 · 数据只在本机 127.0.0.1 流转，不上传任何地方。
        <div style="margin-top:10px"><button id="backBtn">← 返回看板</button></div>
      </div>
    </div>
  </div>
</div>
<script>
const $ = id => document.getElementById(id);
const fmt = (n,d=1) => Number(n||0).toFixed(d);
const pct = n => Math.max(0,Math.min(100,Number(n||0)));
const pillHtml = s => s==='measured' ? '<span class="pill meas">实测</span>'
                  : s==='estimate' ? '<span class="pill">估算</span>' : '';

/* ============ 七段数码管（纯 SVG，无外部字体） ============ */
const SEG={  /* 每段之间留足 6 单位缝，避免辉光把相邻段焊死 */
  a:'5,0 45,0 39,6 11,6',     b:'46,12 46,38 40,34 40,16',
  c:'46,52 46,78 40,74 40,56', d:'5,84 45,84 39,90 11,90',
  e:'4,52 10,56 10,74 4,78',  f:'4,12 10,16 10,34 4,38',
  g:'11,42 39,42 45,45 39,48 11,48 5,45'
};
const DIG={'0':'abcdef','1':'bc','2':'abged','3':'abgcd','4':'fbgc','5':'afgcd',
           '6':'afgedc','7':'abc','8':'abcdefg','9':'abcfgd','-':'g',' ':''};
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
let segId=0;
function segNumber(str, height){
  // str 只含 [0-9 . - ]；返回整段 SVG。段形坐标按 90 高设计，按 H/90 缩放。
  const H=height||56, k=H/90, S=H/90*50, dot=H/90*16, P=H/90*8;   // P：内边距，防辉光被 SVG 边缘裁掉
  const on=css('--led'), off=css('--ghost'), id='g'+(segId++);
  let x=0, shapes='';
  for(const ch of str){
    if(ch==='.'){
      shapes+=`<rect x="${(x+5*k).toFixed(1)}" y="${(H-H/90*14).toFixed(1)}" width="${(H/90*12).toFixed(1)}" height="${(H/90*12).toFixed(1)}" rx="2" fill="${on}" filter="url(#${id})"/>`;
      x+=dot; continue;
    }
    const segs=DIG[ch]??'';
    for(const s in SEG){
      const lit=segs.includes(s);
      shapes+=`<polygon points="${SEG[s]}" transform="translate(${x.toFixed(1)},0) scale(${k.toFixed(3)})" fill="${lit?on:off}" ${lit?`filter="url(#${id})"`:''}/>`;
    }
    x+=S+10;
  }
  const W=Math.max(x, 10);
  return `<svg viewBox="${-P} ${-P} ${W+2*P} ${H+2*P}" width="${(W+2*P).toFixed(1)}" height="${(H+2*P).toFixed(1)}" style="overflow:visible">
    <defs><filter id="${id}" x="-60%" y="-60%" width="220%" height="220%">
      <feGaussianBlur stdDeviation="2.4" result="b"/>
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter></defs>${shapes}</svg>`;
}

/* ============ LED 电平条 ============ */
function ledBar(el, ratio){
  const n=20, lit=Math.round(Math.max(0,Math.min(1,ratio))*n);
  let h='';
  for(let i=0;i<n;i++){
    const zone = i>=n*0.85 ? '--red' : i>=n*0.6 ? '--amber2' : '--green';
    h += i<lit ? `<i style="background:var(${zone});box-shadow:0 0 7px color-mix(in srgb,var(${zone}) 70%,transparent)"></i>`
               : `<i></i>`;
  }
  el.innerHTML=h;
}

/* ============ 点阵历史图（LED 频谱风格，最新样本贴右） ============ */
let lastHist=[];
function drawHist(hist){
  const cv=$('hc'), dpr=window.devicePixelRatio||1;
  const W=cv.clientWidth, H=cv.clientHeight;
  cv.width=W*dpr; cv.height=H*dpr;
  const c=cv.getContext('2d'); c.scale(dpr,dpr); c.clearRect(0,0,W,H);
  const vals=(hist||[]).map(h=>h.total);
  if(!vals.length) return;
  const bw=4, gap=2, base=H-4;
  const cols=Math.floor(W/(bw+gap));
  const data=vals.slice(-cols);
  const start=cols-data.length;                       // 数据不足时整体右移，最新样本贴右边缘
  const maxV=Math.max(60,...data)*1.12;
  const green=css('--green'), amber=css('--amber2'), red=css('--red');
  const off=css('--ghost');
  c.fillStyle=off;
  for(let x=0;x<cols;x++) for(let y=0;y<Math.floor((H-8)/6);y++)
    c.fillRect(x*(bw+gap), base-4-y*6, bw, 4);          // 全底鬼影点阵
  data.forEach((v,i)=>{
    const h=(H-10)*Math.min(1,v/maxV);
    const color = h>(H-10)*0.8 ? red : h>(H-10)*0.55 ? amber : green;
    c.fillStyle=color;
    c.shadowColor=color; c.shadowBlur=6;
    for(let yy=base-4; yy>base-4-h; yy-=6) c.fillRect((start+i)*(bw+gap), yy, bw, 4);
    c.shadowBlur=0;
  });
}

/* ============ 配色切换 ============ */
const LED_KEY='pw-led';
let lastSnap=null;
function applyLed(t,save){
  if(['amber','green','red'].indexOf(t)<0) t='amber';
  document.documentElement.setAttribute('data-led',t);
  document.querySelectorAll('#sw button').forEach(b=>b.classList.toggle('on',b.dataset.c===t));
  if(save){ try{localStorage.setItem(LED_KEY,t)}catch(e){} }
  if(lastHist.length) drawHist(lastHist);   // 切换立即重绘
  renderSegs(lastSnap);
}
document.querySelectorAll('#sw button').forEach(b=>b.onclick=()=>applyLed(b.dataset.c,true));
applyLed((function(){try{return localStorage.getItem(LED_KEY)}catch(e){}})()||'amber',false);

/* ============ 页签 ============ */
document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>{
  document.querySelectorAll('#tabs button').forEach(x=>x.classList.remove('on'));
  b.classList.add('on');
  $('dash').classList.toggle('hide', b.dataset.p!=='dash');
  $('about').classList.toggle('hide', b.dataset.p!=='about');
});
$('backBtn').onclick=()=>document.querySelector('#tabs button[data-p="dash"]').click();

/* ============ 渲染 ============ */
function renderSegs(s){
  if(!s) return;
  const p=s.power, c=s.cpu, g=s.gpu;
  $('segTotal').innerHTML = segNumber(p.total_w.toFixed(1).padStart(6,' '), 64);
  $('segCpu').innerHTML  = segNumber(String(Math.round(p.cpu_w)).padStart(3,' '), 30);
  $('segGpu').innerHTML  = segNumber(String(Math.round(p.gpu_w)).padStart(3,' '), 30);
  $('segTemp').innerHTML = segNumber(g.temp_c!=null?String(Math.round(g.temp_c)).padStart(3,' '):'---', 30);
}
function render(s){
  lastSnap=s;
  const p=s.power, c=s.cpu, m=s.memory, g=s.gpu, d=s.disk, n=s.net;
  $('machine').textContent = `${c.model}  ·  ${g.name||'无独显'}  ·  ${s.meta.os}`;
  $('stamp').innerHTML = `更新 ${s.ts} · 运行 ${Math.floor(s.uptime_s/60)}分${s.uptime_s%60}秒<br>峰值 ${fmt(s.peak.power)} W / CPU ${fmt(s.peak.cpu)}% / GPU ${fmt(s.peak.gpu)}%`;
  renderSegs(s);
  $('peakNote').textContent = `峰值 ${fmt(s.peak.power)} W / 上限 ${fmt(p.total_max_w,0)} W`;
  const set=(id,v,u)=>{$(id).textContent=fmt(v)+(u?' '+u:'');};
  set('vCpuW',p.cpu_w,'W'); set('vGpuW',p.gpu_w,'W');
  set('vCpu',c.util,'%');   set('vMem',m.pct,'%');
  set('vGpu',g.util||0,'%');set('vVram',g.mem_util||0,'%');
  $('pillCpu').outerHTML = `<span class="pill" id="pillCpu">${p.cpu_source==='measured'?'实测':'估算'}</span>`;
  $('pillGpu').outerHTML = `<span class="pill" id="pillGpu">${p.gpu_source==='measured'?'实测':(g.power_limit_w?'':'无N卡')}</span>`;
  ledBar($('bCpuW'), p.cpu_w/(p.total_max_w||300));
  ledBar($('bGpuW'), p.gpu_w/(g.power_limit_w||450));
  ledBar($('bCpu'),  c.util/100);
  ledBar($('bMem'),  m.pct/100);
  ledBar($('bGpu'),  (g.util||0)/100);
  ledBar($('bVram'), (g.mem_util||0)/100);
  $('sCpuW').textContent=`负载 ${fmt(c.util,0)}% · PL1 ${fmt(c.pl1_w,0)}W / PL2 ${fmt(c.pl2_w,0)}W`;
  $('sGpuW').textContent=g.power_limit_w?`上限 ${fmt(g.power_limit_w,0)} W · ${fmt(g.temp_c,0)}°C · 风扇 ${fmt(g.fan_pct,0)}%`:'未检测到 N 卡';
  $('sCpu').textContent=`${c.cores_physical}C/${c.cores_logical}T · ${fmt(c.freq_mhz,0)} MHz`;
  $('sMem').textContent=`${fmt(m.used_gb)} / ${fmt(m.total_gb)} GB · Swap ${fmt(m.swap_pct,0)}%`;
  $('sGpu').textContent=g.name||'无 N 卡读数';
  $('sVram').textContent=g.mem_total_mb?`${fmt(g.mem_used_mb/1024)} / ${fmt(g.mem_total_mb/1024)} GB`:'—';
  const parts=(d.parts||[]).slice(0,4).map(x=>`${x.mount} ${fmt(x.pct,0)}%`).join(' · ')||'—';
  const kvRow=(k,v)=>`<div class="kv"><span>${k}</span><span>${v}</span></div>`;
  $('kvL').innerHTML =
    kvRow('CPU 型号',c.model) + kvRow('CPU 频率',`${fmt(c.freq_mhz,0)} MHz`) +
    kvRow('CPU 温度', c.temp_c!=null?`${fmt(c.temp_c,0)} °C`:'无传感器') +
    kvRow('CPU 功率来源',p.cpu_source==='measured'?'实测 · LibreHardwareMonitor':'估算 · PL1 模型') +
    kvRow('物理 / 逻辑核',`${c.cores_physical} / ${c.cores_logical}`);
  $('kvR').innerHTML =
    kvRow('显卡',g.name||'—') + kvRow('GPU 功率 / 上限',`${fmt(p.gpu_w)} / ${fmt(g.power_limit_w||0,0)} W`) +
    kvRow('磁盘占用',parts) + kvRow('磁盘 IO',`读 ${fmt(d.read_mbs,2)} / 写 ${fmt(d.write_mbs,2)} MB/s`) +
    kvRow('网络',`↑ ${fmt(n.up_mbs,2)} / ↓ ${fmt(n.down_mbs,2)} MB/s`);
  const led=css('--led');
  $('cores').innerHTML=(c.per_core||[]).map(v=>{
    const a=Math.min(1,pct(v)/100);
    return `<span class="core" title="核心 ${fmt(v,0)}%" style="background:${led};opacity:${0.12+a*0.88}"></span>`;
  }).join('');
  lastHist = s.history||[];
  drawHist(lastHist);
}

async function tick(){
  try{
    const r=await fetch('/api/metrics',{cache:'no-store'});
    render(await r.json());
  }catch(e){ $('stamp').textContent='采集服务未响应，重试中…'; }
}
tick(); setInterval(tick,1000);
// 旋转屏幕 / 拖动窗口宽度时立即按新尺寸重绘，不等下一秒的 tick。
window.addEventListener('resize',()=>{ drawHist(lastHist); renderSegs(lastSnap); });

/* ---- 下拉刷新（触屏）：滚到顶继续下拉 → 松手整页重载。 ---- */
(function(){
  const ptr=$('ptr'), arrow=$('ptrArrow');
  const TRIGGER=70;
  let y0=null, dy=0, busy=false;
  const reset=()=>{ ptr.style.transform=''; ptr.classList.remove('ready'); arrow.textContent='↓'; };
  window.addEventListener('touchstart',e=>{
    if(busy) return;
    y0 = window.scrollY<=0 ? e.touches[0].clientY : null;
    dy = 0;
    if(y0===null) reset();
  },{passive:true});
  window.addEventListener('touchmove',e=>{
    if(y0===null||busy) return;
    dy = e.touches[0].clientY - y0;
    if(dy<=0){ reset(); return; }
    const d=Math.min(dy,110);
    ptr.style.transform=`translate(-50%,${d-46}px)`;
    const ready=d>TRIGGER;
    arrow.textContent = ready ? '↑' : '↓';
    ptr.classList.toggle('ready', ready);
  },{passive:true});
  window.addEventListener('touchend',()=>{
    if(y0===null||busy){ y0=null; return; }
    if(dy>TRIGGER){
      busy=true;
      ptr.classList.add('spin');
      ptr.classList.remove('ready');
      ptr.style.transform='translate(-50%,14px)';
      arrow.textContent='⟳';
      setTimeout(()=>location.reload(),450);
    }else reset();
    y0=null; dy=0;
  },{passive:true});
})();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    monitor: Monitor = None

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, HTML, "text/html; charset=utf-8")
        elif path in ("/api/metrics", "/api"):
            self._send(200, json.dumps(self.monitor.snapshot(), ensure_ascii=False),
                       "application/json; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")


def main():
    ap = argparse.ArgumentParser(description="本机功率 / 资源占用实时看板")
    ap.add_argument("--port", type=int, default=8765, help="本地服务端口，默认 8765")
    ap.add_argument("--cpu-tdp", type=int, default=None, help="覆盖 CPU 持续功耗 PL1(W)")
    ap.add_argument("--base-w", type=float, default=45.0, help="主板/内存/磁盘/风扇估算功耗(W)，默认 45")
    ap.add_argument("--interval", type=float, default=1.0, help="采样周期(秒)，默认 1")
    ap.add_argument("--once", action="store_true", help="打印一次快照后退出")
    ap.add_argument("--cli", action="store_true", help="终端循环刷新，不起 Web 服务")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    mon = Monitor(args.cpu_tdp, args.base_w, args.interval)
    if args.once:
        # 快速快照：读 GPU 实测值，跳过慢速 WMI 探测（Web 模式才做完整探测）
        g = mon.sample_gpu()
        if g:
            mon.gpu = g
        time.sleep(0.35)  # 让 CPU 占用率有第二次采样，避免首帧恒为 0
        mon._parts_ready.wait(8.0)  # 磁盘/swap 在子进程里探测，给它几秒
        mon.sample_fast()
        mon.print_once()
        return

    mon.start()
    if args.cli:
        print("终端模式，Ctrl+C 退出")
        try:
            while True:
                mon.print_once()
                time.sleep(2.0)
        except KeyboardInterrupt:
            return

    Handler.monitor = mon
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"看板已启动: {url}")
    print(f"硬件: {mon.cpu_model} | GPU 实测读数: {'可用' if mon.has_nvidia else '不可用'} | CPU PL1 {mon.pl1:.0f}W / PL2 {mon.pl2:.0f}W")
    print("Ctrl+C 退出\n")
    mon.print_once()
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
