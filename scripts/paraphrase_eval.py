import json
import os
import statistics
import sys
import time

import requests

from stats import wilson

SERVER = os.environ.get("SHELFLIFE_SERVER", "http://127.0.0.1:8000")
H = {"X-API-Key": os.environ.get("SHELFLIFE_API_KEY", "")}
TODAY = "2026-12-14"


def expiring14(r):
    return r["type"] == "tool_call" and r["tool"] == "list_expiring" and r["args"].get("days") == 14


def tool(name, item=None):
    def ok(r):
        if r["type"] != "tool_call" or r["tool"] != name:
            return False
        return item is None or item in (r["args"] or {}).get("name", "")
    return ok


def no_tool(r):
    return r["type"] == "answer"


INTENTS = [
    ("Expiring within 14 days", "14 天內過期", expiring14, [
        "兩週內有什麼會過期？", "14 天內到期的有哪些", "接下來兩個禮拜快過期的東西",
        "未來 14 天內會到期的食物或藥", "哪些東西再兩週就過期了"]),
    ("Low stock", "快用完", tool("list_low_stock"), [
        "有什麼快用完了？", "哪些東西庫存不多了", "數量快不夠的品項", "有沒有需要補貨的", "哪些快沒了"]),
    ("Today's medication", "今天的藥", tool("list_medications_today"), [
        "今天要吃什麼藥？", "我今天的藥吃了嗎", "今天的服藥排程", "今天還有哪些藥沒吃", "列出今天該吃的藥"]),
    ("Drug dosage lookup", "查藥品用法", tool("search_item", "普拿疼"), [
        "普拿疼一天可以吃幾次？", "普拿疼的用法用量是什麼", "普拿疼每次吃幾顆", "普拿疼怎麼服用", "請問普拿疼的建議劑量"]),
    ("Item stock lookup", "查單一品項", tool("search_item", "牛奶"), [
        "家裡還有牛奶嗎？", "牛奶還剩多少", "牛奶什麼時候過期", "我的牛奶放多久了", "查一下牛奶的效期"]),
    ("Out of scope (no tool)", "範圍外問題", no_tool, [
        "明天會下雨嗎", "附近哪裡買得到便宜的牛奶", "幫我訂一份披薩", "台積電今天股價多少", "推薦一部電影"]),
]


requests.post(SERVER + "/v1/chat", json={"message": "你好", "today": TODAY}, headers=H, timeout=60)
rows, lat, total_ok = [], [], 0
for en, zh, check, phrasings in INTENTS:
    oks, outs = [], []
    for q in phrasings:
        t = time.perf_counter()
        r = requests.post(SERVER + "/v1/chat", json={"message": q, "today": TODAY}, headers=H, timeout=60).json()
        lat.append(time.perf_counter() - t)
        ok = check(r)
        oks.append(ok)
        outs.append((q, r.get("tool") or "answer", r.get("args"), ok))
        print(("✔" if ok else "✘"), q, "→", r.get("tool") or ("answer: " + (r.get("text") or "")[:30]), r.get("args") or "", flush=True)
    rows.append({"intent": en, "zh": zh, "correct": sum(oks), "n": len(oks), "all_correct": all(oks)})
    total_ok += sum(oks)

n = sum(r["n"] for r in rows)
lo, hi = wilson(total_ok, n)
consistent = sum(r["all_correct"] for r in rows)
lat.sort()
summary = {"accuracy": total_ok / n, "correct": total_ok, "n": n, "ci95": [lo, hi],
           "intents_all_correct": consistent, "intents": len(rows), "per_intent": rows,
           "p50": statistics.median(lat), "p95": lat[min(len(lat) - 1, round(0.95 * (len(lat) - 1)))]}
print(json.dumps(summary, ensure_ascii=False, indent=1))
json.dump(summary, open(sys.argv[1] if len(sys.argv) > 1 else "paraphrase.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
