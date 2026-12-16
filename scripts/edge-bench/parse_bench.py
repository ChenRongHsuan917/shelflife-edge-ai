import json
import re
import statistics as st
import sys
from pathlib import Path

batch, log = Path(sys.argv[1]), Path(sys.argv[2])
rows = []
for p in batch.rglob("*.json"):
    try:
        r = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        print("壞掉的結果：", p.name)
        continue
    if isinstance(r, dict) and "elapsed_ms" in r:
        rows.append(r)


def pct(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, round(q * (len(v) - 1)))]


if rows:
    t = [r["elapsed_ms"] / 1000 for r in rows]
    print(f"OCR 計算時間：{len(t)} 張，P50 {st.median(t):.1f} 秒、P95 {pct(t, .95):.1f} 秒、最快 {min(t):.1f}、最慢 {max(t):.1f}")
    stages = {}
    for r in rows:
        for k, v in (r.get("stage_ms") or {}).items():
            stages.setdefault(k, []).append(v / 1000)
    total = sum(sum(v) for v in stages.values()) or 1
    for k, v in stages.items():
        print(f"  {k:12s} 中位數 {st.median(v):5.1f} 秒，占 {100 * sum(v) / total:4.1f}%")
wall = batch / "wall_ms.txt"
if wall.exists():
    w = [int(x.split()[-1]) / 1000 for x in wall.read_text().split("\n") if len(x.split()) == 2 and x.split()[1].isdigit()]
    print(f"送出照片到收到 OCR 結果（含 HTTP）：{len(w)} 張，P50 {st.median(w):.1f} 秒、P95 {pct(w, .95):.1f} 秒")

phase, ram, swap, power, total_ram = "pre", {"IDLE": [], "START": []}, {"IDLE": [], "START": []}, {"IDLE": [], "START": []}, 0
for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
    if line.startswith("### "):
        phase = line.split()[1]
        continue
    m = re.search(r"RAM (\d+)/(\d+)MB", line)
    sw = re.search(r"SWAP (\d+)/", line)
    p = re.search(r"POM_5V_IN (\d+)/", line) or re.search(r"VDD_IN (\d+)mW", line)
    if phase in ram and m:
        ram[phase].append(int(m.group(1)))
        total_ram = int(m.group(2))
        if sw:
            swap[phase].append(int(sw.group(1)))
        if p:
            power[phase].append(int(p.group(1)))
if ram["START"]:
    print(f"記憶體：閒置 {st.median(ram['IDLE']):.0f} MB，OCR 時峰值 {max(ram['START'])} MB / {total_ram} MB；"
          f"SWAP 閒置 {st.median(swap['IDLE']):.0f} MB，峰值 {max(swap['START'])} MB")
if power["START"]:
    print(f"整機功耗：閒置 {st.mean(power['IDLE']) / 1000:.1f} W，OCR 時平均 {st.mean(power['START']) / 1000:.1f} W、"
          f"峰值 {max(power['START']) / 1000:.1f} W")
else:
    print("功耗：tegrastats 沒有輸出功耗欄位")
