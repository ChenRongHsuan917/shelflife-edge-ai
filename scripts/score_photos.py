import collections
import json
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path[:0] = [str(SRC / "edge"), str(SRC / "server")]
import shelflife_bot as B
import tfda

P = Path(sys.argv[1])
TRUTH = {
    "LINE_ALBUM_Dataset_261214_2.jpg": "衛署藥製字第039277號",
    "LINE_ALBUM_Dataset_261214_3.jpg": "衛部藥輸字第026245號",
    "LINE_ALBUM_Dataset_261214_8.jpg": None,
    "LINE_ALBUM_Dataset_261214_11.jpg": "衛部藥輸字第028168號",
    "item_20260817_032020_772ff3_1.webp": "衛署藥輸字第024808號",
    "item_20260817_075456_c098ad_0.webp": None,
    "item_20260916_145028_69b4e3338ca7014f_1.webp": "no_license_on_photo",
    "item_20260922_220158_7fc93e50a89020a5_1.webp": "衛署藥製字第049833號",
    "item_20260928_201610_a3561ddb74e992b0_1.webp": "衛部藥製字第060898號",
    "item_20261107_161944_125a90d6b8fc7e47_0.webp": "衛署藥製字第050123號",
}
rows = []
for f in sorted((P / "ocr").glob("*.json")):
    r = json.loads(f.read_text(encoding="utf-8"))
    local = B.local_fields(r)
    route = B.choose_route(r, local)
    row = {"file": r["file"], "route": route, "conf": round(r["confidence"] or 0, 3), "chars": len(r["text"]), "name": local["name"],
           "expiry": local["expiry"]}
    if r["file"] in TRUTH:
        want = TRUTH[r["file"]]
        drug, note = tfda.match(r["text"], local["name"])
        got = drug and drug["license_no"]
        row.update(truth=want, got=got, note=note,
                   outcome=("correct" if got == want else "wrong" if got else "refused") if want and want.startswith("衛")
                   else ("wrong" if got else "correct_refusal"))
    rows.append(row)
print("n =", len(rows), "routes:", dict(collections.Counter(r["route"] for r in rows)))
for r in rows:
    if "outcome" in r:
        print(r["outcome"], r["file"][:34], r["truth"], "->", r["got"], "|", r["note"][:30], "| route", r["route"])
(P / "score.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
