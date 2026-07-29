"""批量替换 text-[9px]/text-[10px] → text-[11px](solo-002 S-9 R2 Quick Win)。

依据:solo-001 已对 dashboard 8 卡做过同样替换(text-[10px]/text-[9px] → text-[11px]);
本次扩展到全 frontend,消除 253 处 tiny_font 中的大部分。
11px 仍为小字号但可读,不会破坏紧凑表格布局。
"""
from pathlib import Path
import re

FRONTEND = Path(r"c:\Users\xloin\Music\cc\frontend")
changes = []
for f in FRONTEND.rglob("*.tsx"):
    if "node_modules" in str(f) or ".next" in str(f):
        continue
    txt = f.read_text(encoding="utf-8")
    orig = txt
    # 替换 text-[9px] 和 text-[10px] → text-[11px]
    new = re.sub(r"text-\[9px\]", "text-[11px]", txt)
    new = re.sub(r"text-\[10px\]", "text-[11px]", new)
    if new != orig:
        n9 = orig.count("text-[9px]")
        n10 = orig.count("text-[10px]")
        f.write_text(new, encoding="utf-8")
        rel = f.relative_to(FRONTEND)
        changes.append({"file": str(rel), "text_9px": n9, "text_10px": n10})

total_9 = sum(c["text_9px"] for c in changes)
total_10 = sum(c["text_10px"] for c in changes)
print(f"=== 替换完成 ===")
print(f"修改文件: {len(changes)}")
print(f"text-[9px]  → text-[11px]: {total_9} 处")
print(f"text-[10px] → text-[11px]: {total_10} 处")
print(f"总计: {total_9 + total_10} 处")
print("\n修改文件清单:")
for c in sorted(changes, key=lambda x: -(x["text_9px"] + x["text_10px"])):
    print(f"  {c['file']}: 9px={c['text_9px']}, 10px={c['text_10px']}")
