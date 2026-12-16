import json
import random
import re
import sqlite3
import sys
from pathlib import Path

from stats import wilson

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))
import tfda

N = int(sys.argv[2]) if len(sys.argv) > 2 else 1500
rng = random.Random(42)
db = sqlite3.connect(str(tfda.DB))
db.row_factory = sqlite3.Row
drugs = [dict(r) for r in db.execute("SELECT * FROM drugs")]
sample = rng.sample(drugs, N)

LOOKALIKE = {"0": "O", "1": "l", "2": "Z", "5": "S", "6": "G", "8": "B"}
DIGIT_SWAP = {"0": "8", "1": "7", "2": "7", "3": "8", "4": "1", "5": "6", "6": "5", "7": "1", "8": "3", "9": "8"}


def text_of(d, lic):
    return f"{d['name']}\n{d['ingredients']}\n{lic}"


def edit_number(lic, table, r):
    num = re.search(r"(\d{6}|R\d{5})(?=號)", lic)
    s, e = num.span()
    pos = [i for i in range(s, e) if lic[i] in table]
    if not pos:
        return None
    i = r.choice(pos)
    return lic[:i] + table[lic[i]] + lic[i + 1:]


def noisy_ingredients(text, r):
    def hit(m):
        w = m.group(0)
        i = r.randrange(len(w))
        return w[:i] + w[i + 1:]
    return re.sub(r"[A-Z]{6,}", hit, text)

CONDITIONS = {
    "clean": "Clean text",
    "lookalike": "1 digit read as a look-alike letter (0→O, 8→B …)",
    "digit_swap": "1 digit read as another digit (3→8, 1→7 …)",
    "prefix": "Prefix misread (署→暑, 藥→樂)",
    "ingredients": "Ingredient words missing 1 letter",
    "no_license": "License not captured (name only)",
    "name_garbled": "Name unreadable, ingredient words missing 1 letter",
}

WRONG = []


def run(cond, d):
    lic = d["license_no"]
    name = d["name"]
    if cond == "clean":
        t = text_of(d, lic)
    elif cond == "lookalike":
        new = edit_number(lic, LOOKALIKE, rng)
        if new is None:
            return None
        t = text_of(d, new)
    elif cond == "digit_swap":
        new = edit_number(lic, DIGIT_SWAP, rng)
        if new is None:
            return None
        t = text_of(d, new)
    elif cond == "prefix":
        t = text_of(d, lic.replace("署", "暑").replace("藥", "樂"))
    elif cond == "ingredients":
        t = noisy_ingredients(text_of(d, lic), rng)
    elif cond == "name_garbled":
        t = noisy_ingredients(f"{d['ingredients']}\n{lic}", rng)
        name = ""
    elif cond == "no_license":
        t = f"{d['name']}\n{d['ingredients']}"
    found, _ = tfda.match(t, name)
    if found is None:
        return "refused"
    if found["license_no"] != lic:
        WRONG.append({"condition": cond, "truth": d["name"], "matched": found["name"]})
        return "wrong"
    return "correct"


out = {"n_sampled": N, "db_size": len(drugs), "conditions": {}}
for cond, label in CONDITIONS.items():
    res = [r for r in (run(cond, d) for d in sample) if r]
    n = len(res)
    k = {x: res.count(x) for x in ("correct", "refused", "wrong")}
    out["conditions"][cond] = {"label": label, "n": n, **k,
                               "correct_rate": k["correct"] / n, "wrong_rate": k["wrong"] / n,
                               "correct_ci95": wilson(k["correct"], n), "wrong_ci95": wilson(k["wrong"], n)}
    print(f"{cond:12s} n={n:4d} correct={k['correct']:4d} refused={k['refused']:4d} wrong={k['wrong']:3d}"
          f"  correct={k['correct']/n:.1%}  wrong={k['wrong']/n:.2%} (95% CI up to {wilson(k['wrong'], n)[1]:.2%})")
out["wrong_examples"] = WRONG
for w in WRONG:
    print("  WRONG", w)
json.dump(out, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
