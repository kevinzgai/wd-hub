"""把 Web 看板（wb_app.py 内嵌 PAGE_HTML）切换到 Linear 设计语言。幂等。
只改 CSS 视觉层，不触碰任何 JS 逻辑。保持文件原 CRLF 行尾。
"""
import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = os.path.join(ROOT, "server", "wb_app.py")


def crlf(text):
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


REPS = [
    # 1) 默认主题 → Linear
    (""":root{
  --bg:#0b0e13; --bg2:#0e1116; --panel:#11151c; --panel2:#0b0d11;
  --line:#1e2734; --line2:#2a3546;
  --txt:#e8eef7; --muted:#93a2b8; --dim:#64748b;
  --accent:#22d3ee; --accent2:#67e8f9; --accent-ink:#04222a;
  --ok:#34d399; --warn:#fbbf24; --err:#fb7185; --info:#818cf8;
  --ok-bg:rgba(52,211,153,.12); --warn-bg:rgba(251,191,36,.12);
  --err-bg:rgba(251,113,133,.12); --accent-bg:rgba(34,211,238,.12);
  --info-bg:rgba(129,140,248,.12);
  --shadow:0 18px 40px -24px rgba(0,0,0,.9);
  --mono:"JetBrains Mono","Fira Code",ui-monospace,SFMono-Regular,Consolas,"Courier New",monospace;
  --sans:Inter,system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  --r:14px; --r-sm:10px;
}""", """:root{
  /* Linear 设计系统：近黑原生画布、半透明白色描边、唯一品牌靛紫强调 */
  --bg:#08090a; --bg2:#0f1011; --panel:#191a1b; --panel2:#101112;
  --line:rgba(255,255,255,.08); --line2:rgba(255,255,255,.13);
  --txt:#f7f8f8; --muted:#d0d6e0; --dim:#8a8f98;
  --brand:#5e6ad2; --accent:#7170ff; --accent2:#828fff; --accent-ink:#ffffff;
  --ok:#10b981; --warn:#fbbf24; --err:#f87171; --info:#7a7fad;
  --ok-bg:rgba(16,185,129,.12); --warn-bg:rgba(251,191,36,.12);
  --err-bg:rgba(248,113,113,.12); --accent-bg:rgba(113,112,255,.13);
  --info-bg:rgba(122,127,173,.13);
  --shadow:0 1px 0 0 rgba(255,255,255,.02),0 18px 44px -28px rgba(0,0,0,.95);
  --mono:"Berkeley Mono","JetBrains Mono",ui-monospace,SFMono-Regular,Consolas,"Courier New",monospace;
  --sans:Inter,"SF Pro Display",system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  --r:8px; --r-sm:6px;
}"""),
    # 2) 其余主题统一到靛紫品牌色，背景色相保留
    ("--accent:#7dd3fc; --accent2:#bae6fd;", "--accent:#828fff; --accent2:#a5a4ff;"),
    ("--accent:#f0b862; --accent2:#fbd38d;", "--accent:#8b8cf0; --accent2:#a5a4ff;"),
    ("--accent:#4ade80; --accent2:#86efac;", "--accent:#8b8cf0; --accent2:#a5a4ff;"),
    ("--accent:#0891b2; --accent2:#0e7490;", "--accent:#5e6ad2; --accent2:#4f46e5;"),
    # 3) 字体特征 + 去掉网格底纹，改极简单光晕
    ("""  font-family:var(--sans); font-size:14px; line-height:1.5;
  -webkit-font-smoothing:antialiased; min-height:100vh;
  display:flex; flex-direction:column;
  background-image:
    radial-gradient(900px 420px at 12% -8%, color-mix(in srgb, var(--accent) 12%, transparent), transparent 70%),
    radial-gradient(760px 380px at 92% 0%, color-mix(in srgb, var(--info) 10%, transparent), transparent 72%),
    repeating-linear-gradient(0deg, transparent 0 31px, color-mix(in srgb, var(--line) 34%, transparent) 31px 32px),
    repeating-linear-gradient(90deg, transparent 0 31px, color-mix(in srgb, var(--line) 26%, transparent) 31px 32px);
  background-attachment:fixed;
}""", """  font-family:var(--sans); font-size:14px; line-height:1.5;
  font-feature-settings:"cv01","ss03"; font-weight:510;
  -webkit-font-smoothing:antialiased; min-height:100vh;
  display:flex; flex-direction:column;
  background-image:radial-gradient(1100px 480px at 50% -12%, rgba(94,106,210,.09), transparent 70%);
  background-attachment:fixed;
}"""),
    # 4) 组件视觉：标题字重、指标数字、卡片高光、主按钮、分段控件
    (".metric .big{font-size:24px;font-weight:800;letter-spacing:-.02em;",
     ".metric .big{font-size:24px;font-weight:590;letter-spacing:-.04em;"),
    ('.card::before{content:"";position:absolute;inset:0 0 auto;height:1px;background:linear-gradient(90deg,transparent,color-mix(in srgb,var(--accent) 34%, transparent),transparent);opacity:.75}',
     '.card::before{content:"";position:absolute;inset:0 0 auto;height:1px;background:linear-gradient(90deg,transparent,color-mix(in srgb,var(--accent) 22%, transparent),transparent);opacity:.9}'),
    ('.btn.pri{background:linear-gradient(180deg, color-mix(in srgb,var(--accent) 88%, #fff 6%), var(--accent));color:var(--accent-ink);border-color:transparent}',
     '.btn.pri{background:var(--brand);color:#fff;border-color:transparent}\r\n.btn.pri:hover{background:var(--accent)}'),
    ("  box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--accent) 40%, transparent)}",
     "  box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--accent) 28%, transparent)}"),
    (".btitle h1{font-size:15px;letter-spacing:.06em;font-weight:800}",
     ".btitle h1{font-size:15px;letter-spacing:-.01em;font-weight:590}"),
]


def main():
    with io.open(P, "r", encoding="utf-8", newline="") as f:
        src = f.read()
    out = src
    for old, new in REPS:
        old, new = crlf(old), crlf(new)
        if new in out and old not in out:
            continue  # 已打过补丁
        count = out.count(old)
        assert count == 1, "anchor count %d for %r" % (count, old[:70])
        out = out.replace(old, new, 1)
    if out != src:
        with io.open(P, "w", encoding="utf-8", newline="") as f:
            f.write(out)
    print("Linear visual tokens applied; changed:", out != src)


if __name__ == "__main__":
    main()
