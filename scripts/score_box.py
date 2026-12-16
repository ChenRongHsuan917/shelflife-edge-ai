import json
import re
import sys
from pathlib import Path

from stats import wilson

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))
import tfda

B = Path(sys.argv[1])
rows = []
for f in sorted((B / "ocr").glob("[0-9][0-9][0-9].json")):
    r = json.loads(f.read_text(encoding="utf-8"))
    want = r["license"]
    digits = re.search(r"\d+", want).group(0)
    drug, note = tfda.match(r["ocr_text"], None)
    got = drug and drug.get("license_no")
    on_box = re.sub(r"\s", "", r["pdf_text"]) and digits in re.sub(r"\s", "", r["pdf_text"])
    seen = digits in re.sub(r"\D", "", r["ocr_text"])
    outcome = "correct" if drug and digits in str(got) else "wrong" if drug else "refused"
    rows.append({"id": r["id"], "name": r["name"], "license": want, "outcome": outcome, "note": note, "got": str(got)[:60],
                 "ocr_saw_digits": seen, "pdf_text_has_license": bool(on_box), "has_text_layer": bool(r["pdf_text"].strip()),
                 "conf": r["ocr_conf"]})
n = len(rows)
summary = {k: sum(r["outcome"] == k for r in rows) for k in ("correct", "refused", "wrong")}
print("n =", n, summary)
for k, v in summary.items():
    lo, hi = wilson(v, n)
    print(f"{k}: {v}/{n} = {v/n:.1%}  95% CI {lo:.1%}–{hi:.1%}")
print("OCR 讀到正確的 6 碼號碼:", sum(r["ocr_saw_digits"] for r in rows))
tl = [r for r in rows if r["has_text_layer"]]
print("有文字層的 PDF:", len(tl), " 文字層裡有字號:", sum(r["pdf_text_has_license"] for r in tl))
for r in rows:
    if r["outcome"] != "correct":
        print(r["id"], r["outcome"], r["name"][:18], r["license"], "| OCR 有讀到號碼" if r["ocr_saw_digits"] else "", "|", r["note"][:30], r["got"][:40])
(B / "score.json").write_text(json.dumps({"n": n, "summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
