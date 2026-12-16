from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zlib

ROOT = Path(__file__).resolve().parent
DB_PATH = os.environ.get("SHELFLIFE_DB", str(ROOT / "shelflife.db"))
RULES_PATH = ROOT / "restriction_rules.json"

HIGH = float(os.environ.get("CONF_HIGH", "0.90"))
LOW = float(os.environ.get("CONF_LOW", "0.40"))

REMIND_TIME = os.environ.get("REMIND_TIME", "09:00")
REMIND_DAYS = int(os.environ.get("REMIND_DAYS", "3"))
LOW_STOCK = int(os.environ.get("LOW_STOCK", "5"))

MISSING = "沒讀到，請按「修改」輸入"
ASK_QUANTITY = "請按「修改」輸入數量"
QUANTITY_ONLY = re.compile(r"^\s*(?:\d+|[一二兩三四五六七八九十]+)\s*(?:盒|瓶|罐|包|袋|條|排|個|入|份|支|錠|粒|顆|片|膠囊)\s*$")
EDIT_PROMPT = "請回覆這則訊息來修改第 {} 筆，一行一項，只寫要改的：\n品名 鮮乳\n效期 2026-12-20\n數量 2盒\n成分 生乳"
EDIT_MARK = re.compile(r"修改第 (\d+) 筆")
ASK_PROMPT = "請回覆這則訊息，輸入你的問題。例如：我還有什麼快過期？"
DIET_PROMPT = "請回覆這則訊息，輸入個人禁忌，用頓號分開。例如：大豆過敏、奶素、服用 warfarin"
MED_PROMPT = "請回覆這則訊息來新增，格式是「時間 藥名」。例如：08:00 降血壓藥\n要刪除請回覆「刪除 編號」。例如：刪除 1"
COMMANDS = (
    ("ocr", "📷 拍照辨識食品或藥品"),
    ("list", "📦 查看、修改、刪除庫存"),
    ("expiring", "⏰ 快過期和快用完的品項"),
    ("ask", "💬 用打字問問題"),
    ("diet", "🚫 設定過敏和飲食禁忌"),
    ("med", "💊 設定吃藥提醒"),
    ("today", "✅ 今天的藥、補打卡"),
    ("clear", "🧹 清空庫存"),
    ("help", "❓ 使用說明"),
)
HELP = "ShelfLife 藥食管家\n\n" + "\n".join("/{} {}".format(name, text) for name, text in COMMANDS) + \
    "\n\n私人聊天可以直接傳照片或打字問問題；群組請用上面的指令。\n/diet 刪除 大豆過敏：只刪除一項\n/diet 清除：清除所有個人禁忌"
NEGATED = re.compile(r"(?:不含|無添加|未添加)\s*(?:(?!成\s*[分份]|原料|含有|內含|可能|過敏原|但)[^\s，。,;；:：)）\]】]|(?<=[、/])[ \t\u3000]+)*")
DISCLAIMER = "以上僅供參考，用藥與過敏問題請諮詢醫師或藥師。"


def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL, status TEXT NOT NULL,
            name TEXT, expiry_date TEXT, after_open_days INTEGER, opened_date TEXT, quantity TEXT,
            label_text TEXT, route TEXT, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS restrictions (
            owner INTEGER NOT NULL, text TEXT NOT NULL, PRIMARY KEY (owner, text));
        CREATE TABLE IF NOT EXISTS meds (
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL, name TEXT NOT NULL, time TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS intakes (
            med_id INTEGER NOT NULL, day TEXT NOT NULL, taken_at TEXT NOT NULL, PRIMARY KEY (med_id, day));
        CREATE TABLE IF NOT EXISTS sent (
            owner INTEGER NOT NULL, key TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY (owner, key, day));
    """)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(items)")}
    for column in ("label_info", "tfda", "card"):
        if column not in columns:
            conn.execute("ALTER TABLE items ADD COLUMN {} TEXT".format(column))
            conn.commit()
    if "created" not in {row["name"] for row in conn.execute("PRAGMA table_info(meds)")}:
        conn.execute("ALTER TABLE meds ADD COLUMN created TEXT")
        conn.commit()
    return conn


def query(sql, args=()):
    conn = db()
    try:
        return [dict(row) for row in conn.execute(sql, args)]
    finally:
        conn.close()


def execute(sql, args=()):
    conn = db()
    try:
        with conn:
            cursor = conn.execute(sql, args)
            return cursor.lastrowid if sql.lstrip().upper().startswith("INSERT") else cursor.rowcount
    finally:
        conn.close()


def get_item(item_id, owner):
    rows = query("SELECT * FROM items WHERE id=? AND owner=?", (item_id, owner))
    return rows[0] if rows else None


def active_items(chat_id):
    return query("SELECT * FROM items WHERE owner=? AND status='active' ORDER BY id", (chat_id,))


def info_of(item):
    return json.loads(item.get("label_info") or "{}")


def parse_date(text):
    text = re.sub(r"^\s*(\d{1,2})\s*[-./]\s*(\d{1,2})\s*[-./]\s*(20\d{2})\s*$", r"\3-\2-\1", text or "")
    match = re.match(r"^\s*(\d{2,4})\s*[-./年]\s*(\d{1,2})(?:\s*[-./月]\s*(\d{1,2})\s*日?)?\s*月?\s*$", text or "")
    if not match:
        return None
    year, month, day = int(match.group(1)), int(match.group(2)), match.group(3)
    if not 1 <= month <= 12:
        return None
    if 100 <= year <= 199:
        year += 1911
    elif year < 100:
        year += 2000
    try:
        if day:
            value = date(year, month, int(day))
        else:
            value = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    except ValueError:
        return None
    return value.isoformat() if 2000 <= value.year <= 2100 else None


def now_tw():
    return datetime.utcnow() + timedelta(hours=8)


def stamp(ago=timedelta()):
    return (now_tw() - ago).isoformat(" ")[:19]


def today_tw():
    return now_tw().date()


def days_left(expiry):
    return (datetime.strptime(expiry, "%Y-%m-%d").date() - today_tw()).days


def left_text(expiry):
    if not expiry or not re.match(r"^\d{4}-\d{2}-\d{2}$", expiry):
        return ""
    days = days_left(expiry)
    return "已過期 {} 天".format(-days) if days < 0 else "今天到期" if days == 0 else "剩 {} 天".format(days) if days <= 14 else ""


def expired_warning(item):
    expiry = real_expiry(item)
    if not expiry or days_left(expiry) >= 0:
        return ""
    return "⛔ {}，請不要{}".format(left_text(expiry), "服用" if is_drug(item) else "食用")


def clock_answer(question):
    if not re.search(r"(?:現在|今天|今日|目前).{0,4}(?:幾點|幾號|幾月|星期幾|禮拜幾|日期|時間)", question) or re.search(r"藥|吃|過期|到期", question):
        return None
    now = now_tw()
    return "🕒 台灣時間 {}（{}）{}".format(now.strftime("%Y-%m-%d"), "一二三四五六日"[now.weekday()], now.strftime("%H:%M")), []


def real_expiry(item):
    dates = [item["expiry_date"]] if item.get("expiry_date") else []
    if item.get("opened_date") and item.get("after_open_days"):
        opened = datetime.strptime(item["opened_date"], "%Y-%m-%d").date()
        dates.append((opened + timedelta(days=item["after_open_days"])).isoformat())
    return min(dates) if dates else None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call_server(path, body):
    server, key = os.environ.get("SHELFLIFE_SERVER"), os.environ.get("SHELFLIFE_API_KEY")
    if not server or not key:
        return None
    request = Request(server.rstrip("/") + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-API-Key": key})
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            result = json.loads(response.read(262144).decode("utf-8"))
    except (OSError, ValueError, HTTPException) as exc:
        print("ShelfLife {} failed: {}".format(path, getattr(exc, "code", type(exc).__name__)), file=sys.stderr, flush=True)
        return None
    if not isinstance(result, dict) or result.get("source") != "llm":
        return None
    print("ShelfLife {} ok".format(path), flush=True)
    return result


def best(result, field):
    entries = [e for model in ("fields", "english_fields") for e in result.get(model, {}).get(field, [])
               if str(e.get("value") or "").strip()]
    if field in ("expiration", "manufactured"):
        for group in result.get("date_alternatives", []):
            if group.get("field") == field:
                entries += [{"value": c["value"], "confidence": max([s.get("confidence", 0) for s in c.get("sources", [])] or [0])}
                            for c in group.get("candidates", [])]
    if not entries:
        return None, 0
    top = max(entries, key=lambda e: e.get("confidence", 0))
    unique = {" ".join(str(e["value"]).split()) for e in entries}
    return " ".join(str(top["value"]).split())[:100], top.get("confidence", 0) if len(unique) == 1 else 0


def local_fields(result):
    name, name_conf = best(result, "product_name")
    if not name:
        pairs = [p for p in result.get("ingredient_pairs", []) if p.get("strength")]
        if pairs:
            name, name_conf = "{} {}".format(pairs[0]["ingredient"], pairs[0]["strength"]), 0.5
    expiry, expiry_conf = best(result, "expiration")
    return {"name": name, "name_conf": name_conf, "expiry": parse_date(expiry), "expiry_conf": expiry_conf}


TRACE = re.compile(r"(?:製[程裎]|產[線綫]|設備|廠房|管[線綫綜]|工廠|共用|共線)(?:(?!成\s*[分份]\s*[:：]|品\s*名|營養標示|有效|保存|內容量|每一份)[^。]){0,120}")
OTHER_ALLERGENS = re.compile(r"芝麻|芒果|羊奶|亞硫酸|二氧化硫|種子|螺|頭足|奇異果|蕎麥|燕麥|芹菜|芥末|羽扇豆|豆|麥|奶|乳")
MISREAD = (("簧豆", "黃豆"), ("菲基因", "非基因"))
MAY_MISS = "（可能沒有讀完整，請看包裝）"


def trace_gap(text):
    for match in TRACE.finditer(text or ""):
        listed = re.sub(r"\s", "", match.group())
        parts = [p for p in re.split(r"[、,，/;；:：]", listed) if p and not re.search(r"敏|可能|導致|症狀|產品|生產|設備|廠房|製程", p)]
        if allergens_in(listed) and any(not allergens_in("、" + p) and not OTHER_ALLERGENS.search(p) for p in parts):
            return True
    return False


def label_clear(item):
    return ingredients_clear(item) and (bool(typed_ingredients(item)) or not trace_gap(item["label_text"]))


def short_allergens(printed, found):
    names = [name.replace("麩質穀物", "麩質") for name in found]
    printed = re.split(r"有效|保存|淨重|內容量|成分|營養|原產|製造|注意", printed)[0]
    for part in re.split(r"[、,，;；/及與和]", printed):
        part = re.sub(r"此產品|本產品|可能|內含|含有|含|等|之?過敏原|成分|製品|[\s()（）。:：]|類$|^[有之的]|的$", "", part)
        if not part or re.search(r"^[不無]", part):
            continue
        if any(part in name or part in same_words(name) or name[:2] in part or any(w in part for w in same_words(name)) for name in found):
            continue
        names.append(part)
    return "、".join(names)


def allergens_in(text):
    clean = NEGATED.sub("", text)
    return [rule["allergen"] for rule in load_rules() if rule.get("allergen") and words_found(rule, clean)]


def label_info(result, text):
    info = {}
    pairs = ["{} {}".format(p["ingredient"], p["strength"]) for p in result.get("ingredient_pairs", []) if p.get("strength")]
    for field in ("ingredients", "allergens", "interactions", "license"):
        value, _ = best(result, field)
        info[field] = (value or "").strip("※*x ")[:150]
    if pairs:
        info["ingredients"] = "、".join(pairs[:3])
    printed = re.search(r"過敏原(?:資訊|訊息|標示)?\s*[:：]\s*([^\n。:：]{2,60}(?:(?<=[、,，])\s*\n[^\n。:：]{2,30})?)", text)
    if printed and not info["allergens"]:
        info["allergens"] = re.sub(r"\s", "", re.split(r"[‧•]", printed.group(1))[0]).strip("、,，")
    found = allergens_in(text)
    info["allergens_short"] = short_allergens(info["allergens"], found)[:80] + (MAY_MISS if trace_gap(text) else "")
    info["ocr"] = result.get("confidence")
    found = [name for name in found if name[:2] not in info["allergens"]]
    if found:
        note = "文字中有" + "、".join(found)
        info["allergens"] = "{}（{}）".format(info["allergens"], note) if info["allergens"] else note
    elif not info["allergens"] and re.search(r"(?:內含|含有|包含).{1,24}敏原", text):
        info["allergens"] = info["allergens_short"] = "疑似有標示，但文字不清楚，請直接看包裝"
    return info


def is_drug(item):
    info = info_of(item)
    return bool(official(item) or info.get("license") or DRUG_LABEL.search(re.sub(r"\s", "", item["label_text"] or ""))
                or re.search(r"\d\s*(?:mg|mcg|毫克)", info.get("ingredients") or "", re.IGNORECASE))


KNOWN_INGREDIENTS = re.compile(
    r"糖|麵粉|米粉|豆粉|可可|澱粉|麥芽|小麥|大麥|燕麥|糯米|白米|玉米|馬鈴薯|樹薯|食鹽|鹽|大豆|黃豆|納豆|醬油|醋|味醂|酒精"
    r"|棕[櫚榈]|植物油|大豆油|椰子油|奶油|葵花|橄欖|奶粉|牛奶|牛乳|生乳|鮮乳|乳糖|乳清|乳酸|乳酪|起司|優格|煉乳|雞蛋|蛋黃|蛋白|全蛋|蛋粉"
    r"|杏仁|花生|腰果|核桃|榛果|芝麻|海苔|紫蘇|香料|香草|色素|[紅黃藍綠]色|薄荷|桉葉|明膠|果膠|關華豆膠|鹿角菜|膠|纖維素"
    r"|基因改造|食品級|檸檬|柚|橘|橙|草莓|蘋果|葡萄|芒果|果汁|原汁|濃縮|蜂蜜|咖啡|綠茶|紅茶|茶葉|萃取|維生素|維他命"
    r"|碳酸|磷酸|脂肪酸|硬脂|山梨|卵磷脂|乳化|膨脹|抗氧化|胺基|麩酸|甘油|二氧化矽|氫[化氧]|[鈉鉀鈣鎂]$|^水$|牛肉|豬肉|雞肉|蝦|蟹|魚")
INGREDIENTS_AT = re.compile(r"(?<!主)成\s*[三]?\s*[分份](?!之)|^\s*分\s*(?=[:：])", re.MULTILINE)
INGREDIENTS_END = re.compile(r"內\s*容\s*量|淨\s*重|[此本]產品|敏原|保存|營養標示|有效日|有效期|原產|產地|製造|注意事項|贈品|進口商|用法|每一份|熱量|開封|過敏")
NOT_CLEAR = "成分沒有讀清楚，請直接看包裝，或靠近一點重拍"
DRUG_NOT_CLEAR = "藥盒上沒有讀到完整成分，對食物或藥物過敏請先問藥師"
OFFICIAL_NOT_CLEAR = "食藥署資料只列主成分，對食物或藥物過敏請先問藥師"


def read_ingredients(item):
    if typed_ingredients(item):
        return typed_ingredients(item)
    text = item["label_text"] or ""
    found = list(INGREDIENTS_AT.finditer(text))
    start = (next((m for m in found if re.match(r"\s*[:：]", text[m.end():])), None)
             or next((m for m in found if not text[:m.start()].split("\n")[-1].strip()), None) or (found or [None])[0])
    if not start:
        return ""
    rest = re.sub(r"^\s*[:：]?\s*", "", text[start.end():])
    end = INGREDIENTS_END.search(rest)
    return re.sub(r"\s+", "", rest[:end.start()] if end else rest[:300]).strip("‧•·。、,，:：")


def ingredients_clear(item):
    if typed_ingredients(item):
        return True
    info = info_of(item)
    if isinstance(info.get("ocr"), (int, float)) and info["ocr"] < 0.8:
        return False
    parts = [p for p in re.split(r"[、,，.;；()（）\[\]【】。]", read_ingredients(item)) if p]
    good = sum(1 for p in parts if KNOWN_INGREDIENTS.search(p))
    return bool(parts) and good >= len(parts) * (0.7 if len(parts) >= 4 else 1)


def label_lines(item):
    info = info_of(item)
    lines, squash = [], lambda text: re.sub(r"[\W_]", "", text or "").lower()
    if info.get("typed"):
        lines.append("🏷 成分（你輸入的）：" + short(info["typed"], 60))
    elif is_drug(item):
        approved = official(item).get("ingredients") or ""
        made_of = approved or info.get("ingredients") or ""
        if made_of and (approved or squash(made_of) not in squash(item["name"])):
            lines.append("🏷 成分：" + short(made_of, 60) + (("（食藥署）" if by_license(item) else "（食藥署，依品名比對）") if approved else ""))
    elif ingredients_clear(item):
        lines.append("🏷 成分：" + short(read_ingredients(item), 45))
    else:
        lines.append("🏷 成分：沒讀清楚，請按「修改」輸入")
    allergens = info.get("allergens_short") or info.get("allergens")
    if allergens:
        lines.append("🏷 過敏原：" + allergens)
    if info.get("interactions"):
        lines.append("🔄 交互作用：" + short(info["interactions"], 80))
    return lines


def drug_names(item):
    info = info_of(item)
    return " ".join([item["name"] or "", info.get("typed") or "",
                     "" if by_license(item) and official(item).get("ingredients") else info.get("ingredients") or "", official(item).get("name") or "",
                     official(item).get("name_en") or "", official(item).get("ingredients") or ""])


def drug_cautions(item):
    if not is_drug(item):
        return []
    who, found = drug_names(item).lower(), []
    for rule in load_rules():
        for key, words in (("when", rule["words"]), ("with", rule["restriction"])):
            if rule.get(key) and rule[key] not in found and any(w.lower() in who for w in words):
                found.append(rule[key])
    if not found:
        return ["", "⚠️ 沒有這個藥的禁忌資料，請看{}或問藥師".format("官方仿單" if leaflet_row(item) else "包裝")]
    return ["", "⚠️ 這些情況請勿自行服用，先問醫師或藥師"] + ["・" + text for text in found]


def official(item):
    data = json.loads(item.get("tfda") or "{}")
    return data if data.get("license_no") else {}


def by_license(item):
    return bool(official(item)) and "只依品名" not in (official(item).get("note") or "")


def official_words(item):
    return re.sub(r"\s", "", "|".join(official(item).get(key) or "" for key in ("name", "name_en", "ingredients"))).lower()


def leaflet_row(item, name=""):
    url = official(item).get("leaflet_url", "")
    if not url.startswith("https://mcp.fda.gov.tw/"):
        return []
    return [[("📋 官方仿單" + ("：" + short(name, 20) if name else ""), url)]]


def short(text, limit):
    return text if len(text) <= limit else text[:limit] + "…"


def official_text(item):
    data = official(item)
    lines = ["🏛 食藥署登記資料", (data.get("name") or "").strip()]
    for key, title in (("usage", "💊 用法用量"), ("indication", "🎯 適應症")):
        if data.get(key):
            lines += ["", title, short(data[key].strip(), 800)]
    lines.append("")
    if data.get("category"):
        lines.append("🏷 " + data["category"])
    lines.append("🔢 " + data["license_no"])
    if data.get("note") not in (None, "", "依許可證字號比對"):
        lines.append("（{}）".format(data["note"]))
    return "\n".join(lines)


def package_text(item):
    note = json.loads(item.get("tfda") or "{}").get("note")
    text = "📄 包裝全文（OCR 原文，可能有錯字，劑量請以實際包裝為準）\n\n" + (
        " ".join((item["label_text"] or "").split()) or "沒有文字")
    return text + ("\n\n🏛 " + note if note and not official(item) else "")


def choose_route(result, local):
    confidence = result.get("confidence")
    text = re.sub(r"\s", "", result.get("text") or "")
    if len(text) < 6:
        return "low"
    if not isinstance(confidence, (int, float)):
        return "medium"
    if confidence < LOW:
        return "low"
    if re.search(r"開\s*[封罐瓶]|拆封", text) or DRUG_LABEL.search(text):
        return "medium"
    if (confidence >= HIGH and local["name"] and local["name_conf"] >= HIGH
            and local["expiry"] and local["expiry_conf"] >= HIGH):
        return "high"
    return "medium"


def on_photo(client, chat_id, result, options):
    text = (result.get("text") or "").strip()[:2000]
    for wrong, right in MISREAD:
        text = text.replace(wrong, right)
    local = local_fields(result)
    route = choose_route(result, local)
    item = {"name": local["name"], "expiry": local["expiry"], "days": None, "label": text, "tfda": None}
    note = ""
    if route == "medium":
        confidence = result.get("confidence")
        body = {"ocr_text": text, "ocr_confidence": confidence if isinstance(confidence, (int, float)) and 0 <= confidence <= 1 else 0,
                "item_type": "drug" if result.get("fields", {}).get("license") or result.get("ingredient_pairs") else "food"}
        if local["name"] and result.get("ingredient_pairs"):
            body["nano_guess"] = {"product_name": local["name"]}
        refined = call_server("/v1/ocr/refine", body)
        if refined is None:
            route = "offline"
            note = "Server 連不上，這是 Nano 自己的結果，請仔細對照包裝"
        else:
            item = {"name": refined.get("product_name") or local["name"],
                    "expiry": parse_date(refined.get("expiry_date")) or (
                        local["expiry"] if local["expiry_conf"] >= HIGH else None),
                    "days": refined.get("after_open_days"), "label": refined.get("corrected_text") or text,
                    "tfda": json.dumps(dict(refined.get("tfda") or {}, note=refined.get("tfda_note") or ""), ensure_ascii=False)}
            if item["expiry"] and not (refined.get("confidence") or 0) >= 0.7:
                note = "辨識可能有錯，請仔細對照包裝"
            approved = refined.get("tfda") or {}
            if by_license(item):
                item["name"] = (approved.get("name") or item["name"] or "").strip()[:100]
            elif approved.get("license_no"):
                note = "沒有讀到許可證字號，食藥署資料只用品名比對，請核對品名和含量"
    print("Confidence gate: {}".format(route), flush=True)
    item_id = execute("INSERT INTO items (owner,status,name,expiry_date,after_open_days,quantity,label_text,route,label_info,tfda,created_at)"
                      " VALUES (?,'pending',?,?,?,?,?,?,?,?,?)",
                      (chat_id, item["name"], item["expiry"], item["days"], None, item["label"], route,
                       json.dumps(label_info(result, text), ensure_ascii=False), item["tfda"],
                       stamp()))
    send_card(client, chat_id, item_id, note, options, unclear=route == "low")


def buttons(*rows):
    return {"inline_keyboard": [[{"text": text, "url" if data.startswith("https://") else "callback_data": data}
                                 for text, data in row] for row in rows]}


def item_lines(item):
    waiting = item["status"] == "pending"
    missing = MISSING if waiting else "未填"
    lines = [("💊 " if is_drug(item) else "🍪 ") + (item["name"] or "品名" + missing),
             "📅 效期：" + (item["expiry_date"] or missing) + ("（{}）".format(left_text(item["expiry_date"])) if left_text(item["expiry_date"]) else ""),
             "🔢 數量：" + (item["quantity"] or (ASK_QUANTITY if waiting else missing))]
    if item["after_open_days"]:
        lines.append("📂 開封後：{} 天內用完".format(item["after_open_days"]))
    return lines


def card_text(chat_id, item, note="", unclear=False):
    if is_unclear(item, unclear):
        hits, _ = local_rules(my_restrictions(chat_id), item["label_text"] or "")
        return "\n".join((["⛔ 不建議：" + hits[0], ""] if hits else []) + ["📷 看不清楚，請靠近一點重拍"] + (["⚠️ " + note] if note else []))
    top, bottom = restriction_lines(chat_id, item)
    conflicts = [line for _, line in drug_conflicts(chat_id, item["name"] or "", item_label(item), item, top)]
    if conflicts:
        top, bottom = top + conflicts, [line for line in bottom if "沒有發現衝突" not in line]
    warning = expired_warning(item)
    top = ([warning] if warning else []) + top
    lines = (top + [""] if top else []) + item_lines(item) + label_lines(item) + drug_cautions(item)
    return "\n".join(lines + [""] + bottom + ["⚠️ " + note if note else "僅供參考，請對照包裝"])


def saved_text(item, title="✅ 已存入"):
    warning = expired_warning(item)
    if item["opened_date"]:
        title = "📂 {}開封".format("今天" if item["opened_date"] == today_tw().isoformat() else item["opened_date"] + " ")
        if not warning:
            expiry = real_expiry(item)
            title += "，要在 {} 前用完".format(expiry) if expiry else "（效期未填）"
    return "\n".join(([warning] if warning else []) + [title, ""] + item_lines(item) + label_lines(item))


def is_unclear(item, unclear=False):
    return unclear or (item["route"] == "low" and not (item["name"] or item["expiry_date"] or item["quantity"]))


def card_buttons(item, unclear=False):
    def button(text, action):
        return text, "{}:{}".format(action, item["id"])
    if item["status"] == "active":
        rows = [([] if item["opened_date"] else [button("📂 今天開封", "open")]) + [button("✏️ 修改", "edit"), button("🗑 刪除", "drop")]]
    elif is_unclear(item, unclear):
        return buttons([button("✏️ 自己輸入", "edit"), button("🗑 取消", "drop")])
    else:
        rows = [[button("✅ 存入", "save"), button("✏️ 修改", "edit"), button("🗑 取消", "drop")]]
    if official(item):
        rows.append([button("🏛 食藥署資料", "tfda")] + [b for row in leaflet_row(item) for b in row])
    return buttons(*(rows + [[button("📄 包裝全文", "text")] + ([("📦 回庫存", "list:0")] if item["status"] == "active" else [])]))


PAGE = 8


def stock_rows(items):
    return [{"name": i["name"] or "未命名", "expiry_date": real_expiry(i) or "效期未填", "quantity": i["quantity"]} for i in items]


def stock_view(chat_id, page=0):
    items = active_items(chat_id)
    items.sort(key=lambda i: (real_expiry(i) or "9999", i["id"]))
    waiting = query("SELECT COUNT(*) n FROM items WHERE owner=? AND status='pending'", (chat_id,))[0]["n"]
    clean = [[("🧹 清掉 {} 筆沒存入的照片".format(waiting), "waitask:0")]] if waiting else []
    if not items:
        return "目前沒有庫存，先傳一張包裝照片吧。", buttons(*clean) if clean else None
    last = (len(items) - 1) // PAGE
    page = min(page, last)
    shown = items[page * PAGE:(page + 1) * PAGE]
    text = "目前庫存（效期近的在前）\n" + plain(stock_rows(shown))
    if last:
        text += "\n第 {}／{} 頁，共 {} 項".format(page + 1, last + 1, len(items))
    names = [(short(i["name"] or "未命名", 14), "view:{}".format(i["id"])) for i in shown]
    rows = [names[n:n + 2] for n in range(0, len(names), 2)]
    turn = ([("⬅️ 上一頁", "list:{}".format(page - 1))] if page else []) + ([("下一頁 ➡️", "list:{}".format(page + 1))] if page < last else [])
    return text + "\n\n👇 點品名可以修改或刪除", buttons(*(rows + ([turn] if turn else []) + clean))


def remember_card(item, text):
    execute("UPDATE items SET card=? WHERE id=?", (text, item["id"]))
    return text


def send_card(client, chat_id, item_id, note, options, unclear=False):
    item = get_item(item_id, chat_id)
    text = remember_card(item, card_text(chat_id, item, note, unclear))
    client.send(chat_id, text[:1790], reply_markup=card_buttons(item, unclear), **options)


RANK = {"ok": 0, "unknown": 1, "caution": 2, "avoid": 3}


def load_rules():
    with RULES_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)["rules"]


def words_found(rule, text):
    if rule.get("pattern"):
        return [match.group().strip() for match in re.finditer(rule["pattern"], text)]
    return [word for word in rule["words"] if word.lower() in text.lower()]


def rule_applies(rule, restriction):
    restriction = restriction.lower()
    if rule.get("kind") and re.search(r"過敏|不吃", restriction):
        return False
    if any(key.lower() in restriction for key in rule["restriction"] + rule.get("also", [])):
        return True
    return bool(rule.get("allergen")) and bool(re.search(r"過敏|不吃", restriction)) and any(
        word in restriction for word in [rule["allergen"]] + rule["words"])


def same_words(word):
    for rule in load_rules():
        if rule.get("allergen") and (word == rule["allergen"] or word in rule["words"]):
            return {rule["allergen"]} | set(rule["words"]) if len(rule["allergen"]) > 1 else set(rule["words"])
    return {word}


def local_rules(restrictions, text, item=None):
    rules = load_rules()
    text = NEGATED.sub("", text).lower()
    certain = TRACE.sub("", text)
    names = drug_names(item).lower() if item and is_drug(item) else ""
    known = any(rule.get("kind") and any(w.lower() in names for w in rule["words"] + rule["restriction"]) for rule in rules)
    hits, verdict = [], None
    for rule in rules:
        target = names if rule.get("kind") and known else text
        who = [r for r in restrictions if rule_applies(rule, r)]
        found = words_found(rule, target)
        if rule.get("kind") == "drug" and not (who and found):
            who = [r for r in restrictions if not re.search(r"過敏|不吃", r) and any(w.lower() in r.lower() for w in rule["words"])]
            found = [w for w in rule["restriction"] if w.lower() in target]
        if who and found:
            maybe = "可能" if rule.get("allergen") and not words_found(rule, certain) else ""
            hits.append("{}{}（{}）".format(maybe, rule["reason"], who[0])[:200])
            if verdict is None or RANK[rule["verdict"]] > RANK[verdict]:
                verdict = rule["verdict"]
    return hits, verdict


def has_word(words, text):
    return any(word.lower() in text.lower() for word in words)


def drug_conflicts(chat_id, name, text, item=None, shown=()):
    this = drug_names(item) if item and is_drug(item) else "{}\n{}".format(name, text)
    others = [("med", m["name"], with_ingredients(chat_id, "服用 " + m["name"])) for m in
              query("SELECT name FROM meds WHERE owner=? ORDER BY time", (chat_id,))]
    others += [("stock", i["name"], drug_names(i)) for i in
               active_items(chat_id)
               if is_drug(i) and not (item and i["id"] == item["id"])]
    found = []
    for rule in load_rules():
        kind = rule.get("kind")
        if not kind or kind == "food" and item and is_drug(item) or any(rule["reason"] in line for line in shown):
            continue
        for source, title, tone in (("med", "和你正在吃的「{}」", rule["verdict"]), ("stock", "家裡有「{}」，不要自行一起吃", "caution")):
            if kind == "food" and source == "stock":
                continue
            names = []
            for where, other, words in others:
                hit = has_word(rule["restriction"] + rule.get("also", []), words) and has_word(rule["words"], this) or (
                    kind == "drug" and has_word(rule["words"], words) and has_word(rule["restriction"], this))
                if where == source and hit and other not in names:
                    names.append(other)
            if names:
                found.append((tone, "{} {}：{}".format("⛔" if tone == "avoid" else "⚠️", title.format("、".join(names[:3])) + (
                    "有衝突" if source == "med" and tone == "avoid" else "要注意" if source == "med" else ""), rule["reason"])))
                break
    return sorted(found, key=lambda x: -RANK[x[0]])[:3]


def covered(restrictions, hits):
    return [r for r in restrictions if any("（{}）".format(r) in hit for hit in hits)]


def my_restrictions(chat_id):
    names = []
    for row in query("SELECT text FROM restrictions WHERE owner=?", (chat_id,)):
        if full_restriction(row["text"]) not in names:
            names.append(full_restriction(row["text"]))
    return names


def full_restriction(text):
    known = any(rule.get("allergen") and text in [rule["allergen"]] + rule["words"] for rule in load_rules())
    return text + "過敏" if known else text


def check_restrictions(restrictions, name, label, item=None):
    hits, verdict = local_rules(restrictions, "{}\n{}".format(name, label), item)
    body = {"item_name": (name or "未知品項")[:100], "ingredients": label[:2000],
            "user_restrictions": restrictions[:20], "rule_hits": hits[:20]}
    if verdict:
        body["rule_verdict"] = verdict
    answer = call_server("/v1/restriction/check", body)
    reasons = list(hits)
    if answer and answer.get("verdict") in RANK:
        verdict = max(verdict or "ok", answer["verdict"], key=RANK.get)
        extra = [r for r in answer.get("reasons", []) if isinstance(r, str)]
        if hits:
            extra = [r for r in extra if r.startswith("成分含有") and not any(x in r for x in covered(restrictions, hits))]
        reasons += extra
    if verdict == "ok" and item and ingredients_clear(item) and not label_clear(item):
        return "unknown", ["包裝上的過敏原沒有讀完整，請直接看包裝"]
    if verdict == "ok" and item and not ingredients_clear(item):
        return "unknown", [OFFICIAL_NOT_CLEAR if official(item) else DRUG_NOT_CLEAR if is_drug(item) else NOT_CLEAR]
    return verdict, reasons


TITLES = {"avoid": "⛔ 不建議", "caution": "⚠️ 請注意", "unknown": "❔ 無法確認"}


def item_label(item):
    typed = typed_ingredients(item)
    return "{}\n{}\n{}".format("成分：" + typed if typed else "", official(item).get("ingredients", "")[:500],
                             item["label_text"] or "").strip()


def typed_ingredients(item):
    return info_of(item).get("typed") or ""


def save_typed(item, value):
    info = info_of(item)
    info["typed"] = value
    found = allergens_in("{}\n{}".format(value, item["label_text"] or ""))
    if found:
        info["allergens_short"] = short_allergens(re.sub(r"（?文字中有.*$", "", info.get("allergens") or ""), found)[:80]
    execute("UPDATE items SET label_info=? WHERE id=?", (json.dumps(info, ensure_ascii=False), item["id"]))


def unchecked(restrictions, reasons, item):
    if not item or label_clear(item):
        return []
    said = "".join(reasons)
    return [r for r in restrictions if r not in said]


def restriction_lines(chat_id, item):
    restrictions = my_restrictions(chat_id)
    if not restrictions:
        return [], ["👤 你的禁忌：還沒設定，點 /diet 設定"]
    name, label = item["name"] or "", item_label(item)
    if item["route"] == "low" and not local_rules(restrictions, "{}\n{}".format(name, label), item)[0]:
        return [], ["👤 你的禁忌：❔ 無法確認（照片不清楚）"]
    verdict, reasons = check_restrictions(restrictions, name, label, item)
    if verdict is None:
        return [], ["👤 你的禁忌：❔ 無法確認（Server 連不上）"]
    if verdict in ("avoid", "caution"):
        unverified = unchecked(restrictions, reasons, item)
        reasons = [r[:120] for r in reasons[:3]] or ["請看包裝"]
        title = TITLES[verdict]
        top = [title + "：" + reasons[0]] if len(reasons) == 1 else [title] + ["・" + r for r in reasons]
        if unverified:
            top.append("❔ 無法確認（包裝文字沒讀清楚）：" + "、".join(unverified[:4]))
        return top, []
    if verdict == "unknown":
        return [], ["👤 你的禁忌：❔ 無法確認"] + ["・" + r[:120] for r in reasons[:3]]
    return [], ["👤 你的禁忌：讀到的成分裡沒有發現衝突"]


_CAN = r"(?:可不可以|能不能|適不適合|可以|可否|適合|能)"
_EAT = r"(?:吃|喝|服用|食用|配)"
_END = r"\s*(?:嗎|呢|嘛|吧|[?？。!！]|$)"
CAN_EAT = re.compile(r"^(?P<before>.*?)(?<!不)" + _CAN + r"(?P<middle>[^，,。?？吃喝配]{0,24}?)" + _EAT + r"(?P<thing>.*?)" + _END)
NOT_CAN_EAT = re.compile(r"多少|幾|怎麼|如何|哪|什麼|多久|何時")
TOGETHER = re.compile(r"\s*(?:以及|和|跟|與|、|配)\s*")
FILLER = re.compile(r"^(?:請問|那麼?|這[個包盒瓶罐種]|那[個包盒瓶罐種]|一[點些下]|我|你|他|她|的|\s)+|(?:我|你|他|她|還|也|就|都|再|現在|今天|這樣|是否|到底|已經|過期了?|的話|的|了|\s)+$")
DIET_WORDS = r"過敏|素$|不耐|不吃|不能吃"
BODY_WORDS = r"潰瘍|血壓|血脂|糖尿|懷孕|孕婦|哺乳|小孩|兒童|嬰兒|寶寶|氣喘|痛風|腎|肝|心臟|手術|感冒|發燒|胃痛"
DRUG_LABEL = re.compile(r"指示藥品|處方藥|成藥|適應[症痘]|字第R?\d{5,6}")


THIS_ONE = re.compile(r"(?:這|那|剛剛?|剛才)(?:個|包|盒|瓶|罐|款|種|樣|拍的|那個|東西|些)*(?:東西|食物|零食|藥|食品)?(?:我|還|也|就|是不是|\s)*$")
LATEST = "（最近拍的）"
SCAN = re.compile(r"庫存|家裡|冰箱|存的|有什麼|有沒有|哪些|哪[一]?[個樣種包]|什麼")
SCAN_EAT = re.compile(r"(?:不能|不可以|不可|不適合|不該|不要|可以|能|適合)(?:再)?(?:吃|喝|碰|食用|服用)|過敏|要避開|要注意")
CONTAINS = re.compile(r"(?:含有?|有含有?|加了?|有(?!沒有?不?(?:包?含|加)|不?(?:包?含|加)))\s*(?P<word>[\u4e00-\u9fff]{1,4}?)\s*(?:成分)?(?:的|嗎|呢|[?？]|$)")


def allergen_word(word):
    for name in (word, re.sub(r"(?:類|製品)$", "", word), re.sub(r"(?:類|製品)$", "", word) + "類"):
        if any(rule.get("allergen") and name in [rule["allergen"]] + rule["words"] for rule in load_rules()):
            return name
    return ""


def parse_scan(question):
    question = question.strip()
    start = SCAN.search(question)
    if not start or re.search(r"多少|幾|怎麼|如何|過期|到期|用完|副作用|仿單|成分是", question):
        return None
    if "過敏原" in question and not re.search(r"庫存|家裡|冰箱|存的", question):
        return None
    for match in CONTAINS.finditer(question[start.start():]):
        word = allergen_word(match.group("word"))
        if word:
            return [], word
    if not SCAN_EAT.search(question):
        return None
    if "藥" in question[start.start():] and not re.search(r"不能|不可|不適合|不該|不要|過敏|避開", question):
        return None
    before = re.sub(r"(?:我|的|那|請問|\s)+$", "", question[:start.start()])
    return spoken_restrictions(before), ""


def item_contains(chat_id, question):
    match = re.search(r"^(?P<item>.{2,30}?)(?:裡面?|裏面?)?\s*(?:有沒有|是否|會不會)?(?:含有|有含|含|有)\s*(?P<word>[\u4e00-\u9fff]{1,4}?)\s*(?:成分)?(?:嗎|呢|[?？]|$)",
                      question.strip())
    if not match or re.search(r"過敏|吃|喝", question):
        return None
    word = allergen_word(match.group("word"))
    if not word:
        return None
    items = stored_items(chat_id, tidy(match.group("item")))
    if not items:
        return None
    lines = []
    for item in items:
        text = NEGATED.sub("", "{}\n{}".format(item["name"], item_label(item)))
        found = sorted({w for rule in load_rules() if rule.get("allergen") and rule_applies(rule, "不吃" + word)
                        for w in words_found(rule, text)})
        if found:
            lines.append("{}：有，包裝文字裡有「{}」".format(item["name"], "、".join(found)))
        else:
            lines.append("{}：拍到的包裝文字裡沒有看到{}，但不代表沒有，請再看完整成分。".format(item["name"], word))
    return "\n".join(lines + ["", DISCLAIMER]), []


def name_list(rows, limit=15):
    text = "、".join(name for name, _ in rows[:limit])
    return text + " 等 {} 項".format(len(rows)) if len(rows) > limit else text


def scan_stock(chat_id, question):
    parsed = parse_scan(question)
    if not parsed:
        return None
    spoken, word = parsed
    items = active_items(chat_id)[::-1]
    waiting = query("SELECT id FROM items WHERE owner=? AND status='pending' AND name IS NOT NULL AND created_at>=?",
                    (chat_id, stamp(timedelta(days=1))))
    tail = ["還有 {} 筆拍了但沒有按「存入」，沒有檢查到。".format(len(waiting))] if waiting else []
    if word:
        restrictions = ["不吃" + word]
    else:
        restrictions = my_restrictions(chat_id)
        restrictions += [with_ingredients(chat_id, r) for r in spoken if r not in restrictions]
    taking = [] if word else [with_ingredients(chat_id, "服用 " + m["name"]) for m in query(
        "SELECT DISTINCT name FROM meds WHERE owner=? ORDER BY time", (chat_id,))]
    taking = [t for t in taking if not any(t in r or r in t for r in restrictions if r.startswith("服用"))]
    if not items:
        return "\n\n".join(["目前沒有庫存，請先拍照並按「存入」。"] + tail), []
    if not restrictions and not taking:
        return "還沒有設定個人禁忌，無法檢查。點 /diet 設定，或直接說明，例如「我不能吃黃豆，庫存有什麼不能吃的」。", []
    rules = load_rules()
    ask_server = not word and any(not any(rule.get("allergen") and rule_applies(rule, r) for rule in rules) for r in restrictions)
    groups, checked = {"expired": [], "avoid": [], "caution": [], "unknown": [], "ok": []}, 0
    for item in items:
        name, label = item["name"] or "未命名", item_label(item)
        expired = bool(expired_warning(item))
        if expired:
            groups["expired"].append((name, [left_text(real_expiry(item))]))
        reasons, verdict = local_rules(restrictions + taking, "{}\n{}".format(name, label), item)
        if verdict is None and ask_server and checked < 8:
            checked += 1
            verdict, reasons = check_restrictions(restrictions, name, label, item)
        elif verdict is None and not ask_server:
            verdict = "ok"
        if verdict == "ok" and not label_clear(item):
            verdict = "unknown"
        reasons = sorted(reasons, key=lambda r: not any("（{}".format(x) in r for x in spoken))
        if not expired or word or verdict in ("avoid", "caution"):
            groups[verdict or "unknown"].append((name, reasons if verdict in ("avoid", "caution") else []))
    lines = []
    if groups["expired"] and not word:
        lines.append("\n".join(["⛔ 已經過期，請不要食用"] + ["・{}：{}".format(name, reasons[0]) for name, reasons in groups["expired"]]))
    for key in ("avoid", "caution"):
        if groups[key]:
            title = "🔎 含有{}的品項".format(word) if word else TITLES[key]
            lines.append("\n".join([title] + ["・{}：{}".format(
                name, short("、".join(re.sub(r"（不吃[^）]*）$", "", r) if word else r for r in reasons[:3]), 110) if reasons else "請看包裝") for name, reasons in groups[key]]))
    if not lines:
        lines.append("沒有發現含有{}的品項".format(word) if word else "沒有發現衝突的品項")
    if groups["ok"]:
        lines.append("沒有發現衝突（只根據拍到的包裝文字）：" + name_list(groups["ok"]))
    if groups["unknown"]:
        lines.append("❔ 無法確認（成分沒讀清楚，或規則表沒有資料）：" + name_list(groups["unknown"])
                     + "\n到 /list 點品名，可以補上成分")
    no_data = [t[3:] for t in taking if not any(
        rule.get("kind") and has_word(rule["restriction"] + rule.get("also", []) + rule["words"], t) for rule in rules)]
    if no_data:
        lines.append("❔ 規則表沒有「{}」的交互作用資料，請問藥師".format("、".join(no_data[:5])))
    if not word:
        lines.append("檢查的禁忌：" + "、".join((restrictions + taking)[:10]))
    return "\n\n".join(lines + tail + [DISCLAIMER]), []


def tidy(text):
    return FILLER.sub("", text.strip()).strip(" ，,。?？")


def spoken_restrictions(text):
    found = []
    for part in re.split(r"[，,。；;]|而且|所以|但是?", text):
        part = part.strip()
        allergy = re.search(r"(?:對|我|有|^)\s*([^對有我\s]{1,10}?)\s*過敏", part)
        eating = re.search(r"(不)?(?:能|可以|可|敢|想|應該)?(?:再)?(?:吃|喝|服用|碰)(?:的是|了)?\s*(.{1,20})$", part)
        if allergy:
            found.append(allergy.group(1) + "過敏")
        elif eating:
            thing = tidy(eating.group(2))
            if thing.endswith("素") and len(thing) <= 4:
                found.append("素食" if thing == "素" else thing)
            elif thing == "藥":
                found.append("服用 藥物")
            elif len(thing) >= 2 or eating.group(1):
                found.append(("不吃" if eating.group(1) else "服用 ") + thing)
        elif re.search(BODY_WORDS, part) or re.search(r"(?:全|純|奶|蛋)素", part):
            part = re.sub(r"(?:不能|不可以|不適合|可以|能)(?:吃|喝)?$", "", part)
            found.append(tidy(re.sub(r"^.*?(?:我有|我是|有|是)", "", part))[:20] or part[:20])
    return [r for r in found if r]


def parse_can_eat(question):
    question = re.sub(r"是不是(?:不能|不可以|可以|能)", "可以", question)
    match = CAN_EAT.match(question.strip())
    if not match or NOT_CAN_EAT.search(question):
        return None
    before, middle, thing = match.group("before"), match.group("middle"), tidy(match.group("thing"))
    if THIS_ONE.match(match.group("thing").strip()) or not thing and THIS_ONE.search(before.strip()):
        return [LATEST], spoken_restrictions(THIS_ONE.sub("", before.strip()))
    if not thing:
        parts = re.split(r"[，,。；;]", before)
        before, thing = "，".join(parts[:-1]), tidy(parts[-1])
        inside = re.match(r"^(.*(?:過敏|潰瘍|懷孕))\s*(.+)$", thing)
        if inside:
            before, thing = inside.group(1), tidy(inside.group(2))
    things = [tidy(t) for t in TOGETHER.split(thing)]
    other = re.match(r"^\s*(?:和|跟|與|同時和)\s*(.+?)\s*(?:一起|同時)?\s*$", middle)
    if other:
        things.append(tidy(other.group(1)))
    if not all(things):
        things = [thing]
    if not thing or len(thing) > 40 or thing in ("東西", "藥", "飯", "這個", "那個"):
        return None
    return things[:3], spoken_restrictions(before)


def similar_name(word, name):
    rest = iter(name)
    return len(word) >= 3 and all(char in rest for char in word)


def match_items(items, word):
    words = {word}.union(*(group for group in SAME_NAMES if word in group))
    names = [(i, re.sub(r"\s", "", i["name"] or "").lower()) for i in items]
    return [i for i, name in names if any(w in name for w in words) or len(name) >= 2 and name in word
            or len(word) >= 2 and word in official_words(i)] or [i for i, name in names if similar_name(word, name)]


def stored_items(chat_id, thing):
    if thing == LATEST:
        return query("SELECT * FROM items WHERE owner=? AND status IN ('active','pending') AND name IS NOT NULL"
                     " ORDER BY id DESC LIMIT 1", (chat_id,))
    word = re.sub(r"\s", "", thing).lower()
    return match_items(active_items(chat_id), word)[:3] if len(word) >= 2 else []


def with_ingredients(chat_id, text):
    if not text.startswith("服用 "):
        return text
    for item in stored_items(chat_id, text[3:]):
        ingredients = official(item).get("ingredients", "")
        if ingredients and ingredients.lower() not in text.lower():
            return "{}（{}）".format(text, short(ingredients, 25))
    return text


def can_eat(chat_id, question):
    parsed = parse_can_eat(question)
    if not parsed:
        return None
    things, spoken = parsed
    if things == [LATEST] and not stored_items(chat_id, LATEST):
        return "請先拍照，或告訴我品項名稱，例如「我可以吃黑糖丸嗎」。", []
    restrictions = my_restrictions(chat_id)
    restrictions += [with_ingredients(chat_id, r) for r in spoken if r not in restrictions]
    blocks, related = [], []
    together = []
    for thing in things:
        stored = stored_items(chat_id, thing)
        related += [i for i in stored if i not in related]
        others = [with_ingredients(chat_id, "服用 " + t) for t in things if t != thing]
        for item in stored or [None]:
            label = item_label(item) if item else ""
            name = "{}（{}）".format(item["name"], thing) if item and thing != LATEST and thing not in item["name"] else (item["name"] if item else thing)
            lines = ["【{}】".format(name)]
            expiry = real_expiry(item) if item else None
            if expiry and expiry < today_tw().isoformat():
                lines.append(expired_warning(item))
            if others:
                reasons, verdict = local_rules(restrictions + others, "{}\n{}".format(name, label), item)
                if verdict:
                    together.append((verdict, reasons))
                if len(lines) > 1:
                    blocks.append("\n".join(lines))
                continue
            conflicts = [line for _, line in drug_conflicts(chat_id, name, label, item, local_rules(
                restrictions, "{}\n{}".format(name, label), item)[0])]
            lines += conflicts
            if not restrictions:
                reasons = []
                if len(lines) == 1:
                    lines.append("還沒有設定個人禁忌，無法檢查。點 /diet 設定，或直接說明，例如「我對牛奶過敏，可以喝牛奶嗎」。")
            else:
                verdict, reasons = check_restrictions(restrictions, name, label, item)
                if verdict == "ok" and thing == LATEST and not label:
                    verdict = "unknown"
                if verdict == "ok" and any(not re.search(DIET_WORDS, r) for r in spoken):
                    verdict = "unknown"
                if verdict == "unknown" and not label:
                    reasons = [r for r in reasons if r.startswith(("這是藥品", "規則表沒有"))]
                if conflicts and verdict not in ("avoid", "caution"):
                    reasons = []
                elif verdict is None:
                    lines.append("❔ 無法確認（Server 連不上，本地規則表沒有資料）")
                elif verdict == "ok":
                    lines.append("沒有發現衝突（{}）".format(
                        "只根據拍到的包裝文字，請再看完整成分" if label else "只用名稱判斷，沒有成分資料，拍包裝照片可以再檢查"))
                else:
                    lines.append(TITLES[verdict])
            blocks.append("\n".join(lines + ["・" + r[:120] for r in reasons[:3]]))
    if len(things) > 1:
        reasons = []
        for _, found in together:
            found = [re.sub(r"（服用 .*）$", "", r) for r in found]
            reasons += [r for r in found if r not in reasons]
        title = TITLES[max((v for v, _ in together), key=RANK.get)] if together else "❔ 無法確認（規則表沒有這個組合的資料，請諮詢藥師）"
        blocks.insert(0, "\n".join(["【{}】".format(" ＋ ".join(things)), title] + ["・" + r[:120] for r in reasons[:3]]))
    if restrictions:
        blocks.append("檢查的禁忌：" + "、".join(restrictions[:10]))
    drugs = [i for i in related if official(i) or DRUG_LABEL.search(re.sub(r"\s", "", i["label_text"] or ""))]
    label_answer = call_server("/v1/chat", {"message": "可以吃嗎", "today": today_tw().isoformat(), "tool_result": {
        "tool": "search_item", "args": {}, "result": [chat_row(i) for i in drugs]}}) if drugs else None
    blocks.append(label_answer["text"] if label_answer and label_answer.get("text") else DISCLAIMER)
    for text in spoken:
        related += [i for i in stored_items(chat_id, text.replace("服用 ", "")) if i not in related]
    return "\n\n".join(blocks), [chat_row(i) for i in related]


def chat_row(item):
    row = {"name": item["name"], "expiry_date": real_expiry(item), "quantity": item["quantity"],
           "label_text": ("成分：{}。\n".format(typed_ingredients(item)) if typed_ingredients(item) else "") + (item["label_text"] or ""), "tfda_license": official(item).get("license_no")}
    return {key: value for key, value in row.items() if value}


SAME_NAMES = (("牛奶", "鮮奶", "鮮乳", "牛乳"), ("優格", "優酪乳"), ("雞蛋", "蛋"), ("吐司", "麵包"))


def run_tool(chat_id, tool, args):
    items = active_items(chat_id)
    for item in items:
        item["real_expiry"] = real_expiry(item)
        if typed_ingredients(item):
            item["label_text"] = "成分：{}。\n{}".format(typed_ingredients(item), item["label_text"] or "")
    items.sort(key=lambda i: i["real_expiry"] or "9999")

    def row(item, *extra):
        data = {"name": item["name"], "expiry_date": item["real_expiry"], "quantity": item["quantity"]}
        data.update({key: item[key] for key in extra if item[key]})
        if "label_text" in extra and official(item):
            data["tfda_license"] = official(item)["license_no"]
        return {key: value for key, value in data.items() if value}

    if tool == "list_expiring":
        limit = (today_tw() + timedelta(days=int(args.get("days", 7)))).isoformat()
        return [row(i) for i in items if i["real_expiry"] and i["real_expiry"] <= limit][:50]
    if tool == "search_item":
        word = re.sub(r"\s", "", str(args.get("name") or "")).lower()
        if not word:
            return []
        matched = match_items(items, word) or [
            i for i in items if any(w in re.sub(r"\s", "", i["label_text"] or "").lower() for w in same_words(word))]
        return [row(i, "opened_date", "after_open_days", "label_text") for i in matched][:8]
    if tool == "list_low_stock":
        return [row(i) for i in items if is_low(i["quantity"])][:50]
    if tool == "list_medications_today":
        today = today_tw().isoformat()
        return [{"name": m["name"], "time": m["time"], "taken": bool(m["taken_at"])} for m in query(
            "SELECT m.name, m.time, i.taken_at FROM meds m LEFT JOIN intakes i ON i.med_id=m.id AND i.day=?"
            " WHERE m.owner=? ORDER BY m.time", (today, chat_id))]
    return []


def is_low(quantity):
    match = re.search(r"(\d+)\s*(錠|粒|顆|片|包|膠囊)", quantity or "")
    return bool(match) and int(match.group(1)) <= LOW_STOCK


def plain(rows):
    lines = []
    for row in rows[:10]:
        if "taken" in row:
            lines.append("・{} {}：{}".format(row["time"], row["name"], "已服用" if row["taken"] else "還沒服用"))
        else:
            left = left_text(row.get("expiry_date"))
            lines.append("{}{}　{}{}{}".format(
                "⛔ " if left.startswith("已過期") else "・", row.get("name", "未命名"),
                row.get("expiry_date", "效期未填"), "（{}）".format(left) if left else "",
                "　" + row["quantity"] if row.get("quantity") else ""))
    return "\n".join(lines) or "沒有找到相關品項。"


def offline_answer(chat_id, question):
    if re.search(r"快用完|不足|快沒", question):
        rows = run_tool(chat_id, "list_low_stock", {})
    elif re.search(r"藥.*[吃服]|[吃服].*藥", question):
        rows = run_tool(chat_id, "list_medications_today", {})
    elif re.search(r"過期|到期", question):
        rows = run_tool(chat_id, "list_expiring", {"days": 7})
    else:
        items = active_items(chat_id)
        rows = stock_rows(
            i for i in items if any(i["name"][n:n + 2].lower() in question.lower() for n in range(len(i["name"]) - 1))
            or any(w in official_words(i) for w in re.findall(r"[a-z]{4,}", question.lower())))
    return "（Server 連不上，以下是 Nano 直接查到的資料）\n" + plain(rows)


CLEAR_ALL = re.compile(r"^(?:請|幫我|把)*\s*(?:清空|清除|清光|清掉|刪除|刪掉)\s*(?:全部|所有|整個)?的?\s*(?:庫存|品項)\s*(?:全部|都)?(?:清空|清除|清光|清掉|刪除|刪掉)?[。!！]*$"
                       r"|^(?:請|幫我|把)*\s*(?:全部|所有|整個)?的?\s*(?:庫存|品項)\s*(?:全部|都)?\s*(?:清空|清除|清光|清掉|刪除|刪掉)[。!！]*$")


def ask_clear(client, chat_id, options):
    count = query("SELECT COUNT(*) n, MAX(id) last FROM items WHERE owner=? AND status IN ('active','pending')", (chat_id,))[0]
    saved = query("SELECT COUNT(*) n FROM items WHERE owner=? AND status='active'", (chat_id,))[0]["n"]
    if not count["n"]:
        client.send(chat_id, "目前沒有庫存，不用清空。", **options)
        return
    waiting = count["n"] - saved
    client.send(chat_id, "🧹 確定要清空庫存嗎？\n\n會刪除 {} 個品項{}，刪除後不能在 Bot 復原。\n過敏禁忌和吃藥提醒會保留。".format(
        saved, "，以及 {} 筆還沒按「存入」的照片".format(waiting) if waiting else ""), reply_markup=buttons(
            [("🧹 確定清空", "clearall:{}".format(count["last"])), ("取消", "clearno:0")]), **options)


SHOW_ALL = "SHOW_ALL"
_PLACE = r"(?:我們?的?)?(?:家裡|家中|冰箱|庫存|櫃子)(?:裡面?|內|中)?"
_THINGS = r"東西|食物|食品|零食|藥品?|品項|物品|庫存"
_TAIL = r"(?:嗎|呢|啊)?[?？。!！]*$"
ASK_ALL = re.compile(r"^(?:請問|那){0,2}(?:" + _PLACE + r")?(?:我們|我|現在|目前|總共|一共|還|都){0,4}(?:有|剩下|剩|存|放)(?:了|著)?(?:什麼|哪些)(?P<kind>" + _THINGS + r")?" + _TAIL
                     + r"|^(?:請|幫我|我想|我要){0,3}(?:列出|顯示|查看|看|查)(?:一下)?(?:我|全部|所有|目前|現在|的){0,4}庫存(?:清單)?" + _TAIL)
HAVE = re.compile(r"^(?:請問|那){0,2}(?P<place>" + _PLACE + r")?(?:我們|我|現在|目前|還){0,4}(?P<ask>有沒有|是否有|有)(?P<thing>.{1,12}?)(?P<end>嗎|呢)?[?？。!！]*$")
NOT_HAVE = re.compile(r"含|加|過敏|吃|喝|用|服|過期|到期|快|開封|禁忌|什麼|哪|幾|多少|可以|能|成[分份]|注意|提醒|問題")


def stock_lines(items):
    rows = stock_rows(items)
    rows.sort(key=lambda r: r["expiry_date"] if r["expiry_date"][0].isdigit() else "9999")
    return plain(rows) + ("\n（共 {} 項，其餘請看 /list）".format(len(rows)) if len(rows) > 10 else "")


def ask_stock(chat_id, question):
    question = re.sub(r"\s", "", question)
    if len(question) > 40:
        return None
    items = active_items(chat_id)
    match = ASK_ALL.match(question)
    if match:
        kind = match.group("kind") or ""
        if kind[:1] == "藥":
            drugs = [i for i in items if is_drug(i)]
            return (("庫存裡的藥品（效期近的在前）\n" + stock_lines(drugs) if drugs else "庫存裡沒有看到藥品。")
                    + "\n\n今天要吃的藥請看 /today"), []
        if kind in ("食物", "食品", "零食"):
            foods = [i for i in items if not is_drug(i)]
            return "庫存裡的食品（效期近的在前）\n" + stock_lines(foods) if foods else "庫存裡沒有看到食品。", []
        return SHOW_ALL, []
    match = HAVE.match(question)
    if not match or match.group("ask") == "有" and not match.group("end") or NOT_HAVE.search(match.group("thing")):
        return None
    thing = match.group("thing").lower()
    if re.match(r"^(?:" + _THINGS + r")$", thing):
        return ask_stock(chat_id, "有什麼" + thing)
    found = match_items(items, thing)
    purpose = thing[:-1] if thing.endswith("藥") and len(thing) >= 3 else ""
    if purpose and not found:
        drugs = [i for i in items if is_drug(i) and purpose in re.sub(r"\s", "", i["label_text"] or "")]
        if drugs:
            return "包裝文字提到「{}」的藥品\n{}\n\n用途和用法請看包裝，或請問藥師。".format(purpose, stock_lines(drugs)), []
    allergen = allergen_word(thing)
    if not found and not allergen and not match.group("place"):
        return None
    parts = ["庫存裡和「{}」有關的品項\n".format(thing) + stock_lines(found) if found else
             "庫存裡沒有找到「{}」。還沒按「存入」的不會列出。".format(thing)]
    if allergen:
        inside = [i for i in items if i not in found and local_rules(["不吃" + allergen], "{}\n{}".format(i["name"], item_label(i)))[0]]
        if inside:
            kinds = [rule["allergen"] for rule in load_rules() if rule.get("allergen") and rule_applies(rule, "不吃" + allergen)]
            parts.append("包裝文字裡有{}成分的品項，過敏請注意\n{}".format("、".join(kinds), stock_lines(inside)))
    return "\n\n".join(parts), []


def send_view(client, chat_id, view, options):
    text, markup = view
    client.send(chat_id, text, **(dict(options, reply_markup=markup) if markup else options))


def send_answer(client, chat_id, question, options):
    question = question.strip()[:300]
    if CLEAR_ALL.match(question):
        ask_clear(client, chat_id, options)
        return
    text, rows = (clock_answer(question) or item_contains(chat_id, question) or ask_stock(chat_id, question)
                  or scan_stock(chat_id, question) or can_eat(chat_id, question) or answer(chat_id, question))
    if text == SHOW_ALL:
        send_view(client, chat_id, stock_view(chat_id), options)
        return
    licenses = [r["tfda_license"] for r in rows if r.get("tfda_license")]
    found, links = set(), []
    if licenses:
        for item in active_items(chat_id):
            license_no = official(item).get("license_no")
            if license_no in licenses and license_no not in found and len(links) < 3:
                found.add(license_no)
                links += leaflet_row(item, item["name"])
    if links:
        options = dict(options, reply_markup=buttons(*links))
        if re.search(r"禁忌|副作用|交互|一起[吃服用]|注意|[能以合][吃喝服配]|孕|小孩", question):
            text += "\n\n📋 完整的禁忌、副作用和交互作用，請按下方按鈕看食藥署官方仿單。"
    client.send(chat_id, text, **options)


def answer(chat_id, question):
    body = {"message": question, "today": today_tw().isoformat()}
    first = call_server("/v1/chat", body)
    if first is None:
        return offline_answer(chat_id, question), []
    if first.get("type") == "answer":
        return first.get("text") or "請換個方式問問看。", []
    if first.get("tool") == "list_all":
        return SHOW_ALL, []
    rows = run_tool(chat_id, first.get("tool"), first.get("args") or {})
    body["tool_result"] = {"tool": first.get("tool"), "args": first.get("args") or {}, "result": rows}
    second = call_server("/v1/chat", body)
    return (second or {}).get("text") or "（Server 連不上，以下是 Nano 直接查到的資料）\n" + plain(rows), rows


def on_message(client, message, in_group, bot_name, options):
    text = (message.get("text") or "").strip()
    if not text:
        return False
    chat_id = message["chat"]["id"]
    reply = message.get("reply_to_message") or {}
    from_bot = bool(reply.get("from", {}).get("is_bot")) and (
        not bot_name or reply["from"].get("username", "").lower() == bot_name)
    reply_text = reply.get("text") or ""
    if not text.startswith("/"):
        edit = EDIT_MARK.search(reply_text) if from_bot else None
        if edit:
            edit_item(client, chat_id, int(edit.group(1)), text, options)
        elif from_bot and reply_text.endswith(DIET_PROMPT):
            diet_changed(client, chat_id, text, options)
        elif from_bot and reply_text.endswith(MED_PROMPT):
            client.send(chat_id, set_med(chat_id, text), **options)
        elif not in_group or (from_bot and reply_text == ASK_PROMPT):
            send_answer(client, chat_id, text, options)
        else:
            return False
        return True

    command, _, rest = text.partition(" ")
    command, _, target = command.lower().partition("@")
    if target and target != bot_name and bot_name:
        return False
    rest = rest.strip()
    if command in ("/start", "/help"):
        client.send(chat_id, HELP, **options)
    elif command == "/ask":
        if rest:
            send_answer(client, chat_id, rest, options)
        else:
            client.send(chat_id, ASK_PROMPT, reply_markup={"force_reply": True, "selective": True}, **options)
    elif command == "/list":
        send_view(client, chat_id, stock_view(chat_id), options)
    elif command == "/diet":
        if rest:
            diet_changed(client, chat_id, rest, options)
        else:
            text, markup = diet_view(chat_id)
            if markup:
                send_view(client, chat_id, (text, markup), options)
            else:
                client.send(chat_id, text + "\n\n" + DIET_PROMPT, reply_markup={"force_reply": True, "selective": True}, **options)
    elif command == "/med":
        if rest:
            client.send(chat_id, set_med(chat_id, rest), **options)
        else:
            client.send(chat_id, set_med(chat_id, "") + "\n\n" + MED_PROMPT,
                        reply_markup={"force_reply": True, "selective": True}, **options)
    elif command == "/today":
        send_view(client, chat_id, med_view(chat_id, today_tw().isoformat()), options)
    elif command in ("/expiring", "/remind"):
        days = 14 if command == "/expiring" else REMIND_DAYS
        client.send(chat_id, daily_text(chat_id, days) or "{} 天內沒有快過期的品項，也沒有快用完的。".format(days), **options)
    elif command == "/clear":
        ask_clear(client, chat_id, options)
    elif command == "/ocr" and not in_group:
        client.send(chat_id, "直接傳一張包裝照片給我就可以。", **options)
    else:
        return False
    return True


def diet_changed(client, chat_id, text, options):
    send_view(client, chat_id, (set_diet(chat_id, text), diet_view(chat_id)[1]), options)
    waiting = query("SELECT id FROM items WHERE owner=? AND status='pending' AND created_at>=? ORDER BY id DESC LIMIT 1",
                    (chat_id, stamp(timedelta(minutes=30))))
    if waiting:
        send_card(client, chat_id, waiting[0]["id"], "", options)


DIET_GONE = "🗑 已刪除："
DIET_REMOVE = re.compile(r"^(?:刪除|刪掉|移除|取消|清除)\s*[:：]?\s*(.+)$")


def diet_view(chat_id):
    names = my_restrictions(chat_id)
    if not names:
        return "目前的個人禁忌：尚未設定", None
    rows = [[("🗑 刪除 " + short(name, 20), "undiet:{}".format(diet_key(name)))] for name in names[:20]]
    return "目前的個人禁忌：" + "、".join(names), buttons(*(rows + [[("➕ 新增", "adddiet:0")]]))


def diet_key(name):
    return zlib.crc32(name.encode("utf-8")) & 0xffffffff


def remove_diet(chat_id, name):
    done = 0
    for row in query("SELECT text FROM restrictions WHERE owner=?", (chat_id,)):
        if name in (row["text"], full_restriction(row["text"])) or full_restriction(name) == full_restriction(row["text"]):
            done += execute("DELETE FROM restrictions WHERE owner=? AND text=?", (chat_id, row["text"]))
    return bool(done)


def set_diet(chat_id, text):
    text = text.strip()
    if re.match(r"^(?:清除|(?:清除|刪除|刪掉)\s*(?:全部|所有)|全部(?:清除|刪除|刪掉))$", text):
        execute("DELETE FROM restrictions WHERE owner=?", (chat_id,))
        return "已清除個人禁忌。"
    remove, note = DIET_REMOVE.match(text), ""
    if remove:
        names = [part.strip() for part in re.split(r"[、,，;；\n]+", remove.group(1)) if part.strip()]
        done = [name for name in names if remove_diet(chat_id, name)]
        missing = [name for name in names if name not in done]
        note = ("🗑 已刪除：{}\n".format("、".join(done)) if done else "") + (
            "找不到「{}」，沒有刪除。\n".format("、".join(missing)) if missing else "")
    elif text in ("刪除", "刪掉", "移除", "取消"):
        note = "請點下面的按鈕，選擇要刪除哪一項。\n" if my_restrictions(chat_id) else ""
    else:
        for part in re.split(r"[、,，;；\n]+", text):
            if part.strip():
                execute("INSERT OR IGNORE INTO restrictions VALUES (?,?)", (chat_id, part.strip()[:50]))
    return note + diet_view(chat_id)[0]


def set_med(chat_id, text):
    remove = re.match(r"^刪除\s*(\d+)$", text)
    add = re.match(r"^(\d{1,2})[:：](\d{2})\s+(.+)$", text)
    if remove:
        done = execute("DELETE FROM meds WHERE id=? AND owner=?", (int(remove.group(1)), chat_id))
        return "已刪除。" if done else "找不到這個編號。"
    if add and int(add.group(1)) < 24 and int(add.group(2)) < 60:
        execute("INSERT INTO meds (owner,name,time,created) VALUES (?,?,?,?)",
                (chat_id, add.group(3).strip()[:50], "{:02d}:{}".format(int(add.group(1)), add.group(2)), today_tw().isoformat()))
    elif text:
        return "看不懂這個格式，請寫成「08:00 降血壓藥」。點 /med 再試一次。"
    rows = query("SELECT * FROM meds WHERE owner=? ORDER BY time", (chat_id,))
    return "吃藥提醒：\n" + ("\n".join("{}. {} {}".format(m["id"], m["time"], m["name"]) for m in rows) or "尚未設定")


def yesterday():
    return (today_tw() - timedelta(days=1)).isoformat()


def med_view(chat_id, day):
    today, clock = today_tw().isoformat(), now_tw().strftime("%H:%M")
    meds = query("SELECT m.*, i.taken_at FROM meds m LEFT JOIN intakes i ON i.med_id=m.id AND i.day=?"
                 " WHERE m.owner=? ORDER BY m.time, m.id", (day, chat_id))
    if not meds:
        return "還沒有設定吃藥提醒，點 /med 新增。", None
    had_yesterday = any(not m["created"] or m["created"] <= yesterday() for m in meds)
    meds = [m for m in meds if m["taken_at"] or not m["created"] or m["created"] <= day]
    lines, rows, missed = [], [], False
    for med in meds[:20]:
        title, data = "{} {}".format(med["time"], med["name"]), "log:{}:{}:".format(med["id"], day)
        if med["taken_at"]:
            at = med["taken_at"][11:16] if med["taken_at"][:10] == day else "{}/{} {}".format(
                med["taken_at"][5:7], med["taken_at"][8:10], med["taken_at"][11:16])
            lines.append("✅ {}：已服用（{} 打卡）".format(title, at))
            rows.append([("↩️ 取消打卡 " + short(title, 18), data + "0")])
        elif day < today or med["time"] <= clock:
            missed = True
            lines.append("⬜ {}：還沒打卡".format(title))
            rows.append([("✅ 補打卡 " + short(title, 18), data + "1")])
        else:
            lines.append("🕒 {}：還沒到時間".format(title))
    head = "💊 {}的藥（{}/{}{}）".format("今天" if day == today else "昨天", day[5:7], day[8:10], " " + clock if day == today else "")
    if missed:
        lines += ["", "已經吃了才補打卡。忘記吃的話，不要自己加倍補吃，請先問藥師。"]
    if day != today:
        rows.append([("📅 看今天", "day:" + today)])
    elif had_yesterday:
        rows.append([("📅 看昨天", "day:" + yesterday())])
    return "\n".join([head] + (lines or ["沒有紀錄"])), buttons(*rows) if rows else None


def edit_item(client, chat_id, item_id, text, options):
    item = get_item(item_id, chat_id)
    if not item or item["status"] not in ("pending", "active"):
        client.send(chat_id, "這筆資料已經處理過了。", **options)
        return
    errors, changed, unused = [], False, []
    for line in text.splitlines():
        if QUANTITY_ONLY.match(line):
            line = "數量 " + line.strip()
        match = re.match(r"^\s*(品名|名稱|效期|有效日期|數量|成[分份]|原料)\s*[:：]?\s*(.+?)\s*$", line)
        if not match:
            if line.strip():
                unused.append(short(line.strip(), 20))
            continue
        if re.match(r"成|原", match.group(1)):
            save_typed(get_item(item_id, chat_id), match.group(2)[:300])
            changed = True
            continue
        key, value = match.group(1), match.group(2)[:100]
        if key in ("效期", "有效日期"):
            value = parse_date(value)
            if not value:
                errors.append("日期格式看不懂，請寫成 2026-12-20。")
                continue
        column = {"品名": "name", "名稱": "name", "數量": "quantity"}.get(key, "expiry_date")
        execute("UPDATE items SET {}=? WHERE id=?".format(column), (value, item_id))
        changed = True
    if not changed and not errors:
        errors.append("沒有看到要修改的內容，請寫成「品名 鮮乳」這樣的格式。")
    elif unused:
        errors.append("這幾行看不懂，沒有存：" + "、".join(unused[:3]))
    if item["status"] == "active":
        item = get_item(item_id, chat_id)
        title = "✏️ 庫存已更新" if changed else "庫存沒有變動"
        client.send(chat_id, (title + "\n\n" + card_text(chat_id, item, " ".join(errors)))[:1790], reply_markup=card_buttons(item), **options)
        return
    send_card(client, chat_id, item_id, " ".join(errors), options)


def on_callback(client, callback, allowed):
    message = callback.get("message") or {}
    chat_id = message.get("chat", {}).get("id")
    if chat_id not in allowed:
        return
    action, _, rest = (callback.get("data") or "").partition(":")
    options = {"message_thread_id": message["message_thread_id"]} if message.get("is_topic_message") else {}
    notice = ""
    if action == "taken" and re.match(r"^\d+:\d{4}-\d{2}-\d{2}$", rest):
        med_id, day = rest.split(":")
        meds = query("SELECT * FROM meds WHERE id=? AND owner=?", (int(med_id), chat_id))
        if meds:
            execute("INSERT OR IGNORE INTO intakes VALUES (?,?,?)", (int(med_id), day, stamp()))
            notice = "已記錄"
            replace(client, message, "✅ {} {} 已服用".format(meds[0]["time"], meds[0]["name"]))
    elif action == "clearall" and rest.isdigit():
        done = execute("UPDATE items SET status='removed' WHERE owner=? AND status IN ('active','pending') AND id<=?", (chat_id, int(rest)))
        notice = "已清空"
        replace(client, message, "🧹 已清空庫存（共 {} 筆）".format(done) if done else "庫存已經是空的了")
    elif action == "list" and rest.isdigit():
        refresh(client, message, *stock_view(chat_id, int(rest)))
    elif action == "adddiet":
        client.send(chat_id, DIET_PROMPT, reply_markup={"force_reply": True}, **options)
    elif action == "undiet" and rest.isdigit():
        name = next((n for n in my_restrictions(chat_id) if diet_key(n) == int(rest)), None)
        if name and remove_diet(chat_id, name):
            notice = "已刪除"
        else:
            notice = "這一項已經刪除了"
        text, markup = diet_view(chat_id)
        if name:
            rows = [[{"text": "↩️ 復原", "callback_data": "rediet:0"}]] + (markup or {"inline_keyboard": []})["inline_keyboard"]
            text, markup = "{}{}，之後不會再檢查這一項\n\n{}".format(DIET_GONE, name, text), {"inline_keyboard": rows}
        refresh(client, message, text, markup)
    elif action == "rediet":
        gone = re.match("^" + DIET_GONE + r"(.+)，之後不會再檢查這一項$", (message.get("text") or "").split("\n")[0])
        if gone:
            execute("INSERT OR IGNORE INTO restrictions VALUES (?,?)", (chat_id, gone.group(1)[:50]))
        notice = "已復原" if gone else "沒辦法復原，請重新輸入"
        refresh(client, message, *diet_view(chat_id))
    elif action == "waitask":
        count = query("SELECT COUNT(*) n, MAX(id) last FROM items WHERE owner=? AND status='pending'", (chat_id,))[0]
        if count["n"]:
            refresh(client, message, "🧹 確定要清掉 {} 筆沒存入的照片嗎？\n\n已經存入的庫存不會變動。".format(count["n"]),
                    buttons([("🧹 確定清掉", "waitdel:{}".format(count["last"])), ("取消", "list:0")]))
        else:
            notice = "沒有需要清掉的照片"
    elif action == "waitdel" and rest.isdigit():
        done = execute("UPDATE items SET status='removed' WHERE owner=? AND status='pending' AND id<=?", (chat_id, int(rest)))
        notice = "已清掉 {} 筆".format(done)
        refresh(client, message, *stock_view(chat_id))
    elif action == "day" and rest in (today_tw().isoformat(), yesterday()):
        refresh(client, message, *med_view(chat_id, rest))
    elif action == "log" and re.match(r"^\d+:\d{4}-\d{2}-\d{2}:[01]$", rest):
        med_id, day, on = rest.split(":")
        if day not in (today_tw().isoformat(), yesterday()):
            notice = "只能補今天和昨天的"
        elif not query("SELECT 1 FROM meds WHERE id=? AND owner=?", (int(med_id), chat_id)):
            notice = "這個提醒已經刪除了"
        else:
            if on == "1":
                execute("INSERT OR IGNORE INTO intakes VALUES (?,?,?)", (int(med_id), day, stamp()))
            else:
                execute("DELETE FROM intakes WHERE med_id=? AND day=?", (int(med_id), day))
            notice = "已補打卡" if on == "1" else "已取消打卡"
            refresh(client, message, *med_view(chat_id, day))
    elif action == "clearno":
        notice = "已取消"
        replace(client, message, "已取消，庫存沒有變動。")
    elif rest.isdigit():
        item = get_item(int(rest), chat_id)
        if not item:
            notice = "找不到這筆資料"
        elif action == "save" and item["status"] == "pending":
            if not item["name"]:
                notice = "還沒有品名，請先按「修改」"
            else:
                execute("UPDATE items SET status='active' WHERE id=?", (item["id"],))
                item["status"] = "active"
                notice = expired_warning(item) or "已存入"
                replace(client, message, remember_card(item, saved_text(item)), card_buttons(item))
        elif action == "edit" and item["status"] in ("pending", "active"):
            client.send(chat_id, EDIT_PROMPT.format(item["id"]), reply_markup={"force_reply": True}, **options)
        elif action == "view" and item["status"] == "active":
            refresh(client, message, saved_text(item, "📦 庫存"), card_buttons(item))
        elif action == "undo" and item["status"] == "removed":
            execute("UPDATE items SET status='active' WHERE id=?", (item["id"],))
            item["status"] = "active"
            notice = "已復原"
            refresh(client, message, saved_text(item), card_buttons(item))
        elif action in ("tfda", "text", "back") and item["status"] in ("pending", "active"):
            if action == "back" or (action == "tfda" and not official(item)):
                text = saved_text(item) if item["status"] == "active" else item["card"] or remember_card(item, card_text(chat_id, item))
                markup = card_buttons(item)
            else:
                text = official_text(item) if action == "tfda" else package_text(item)
                markup = buttons([("⬅️ 返回", "back:{}".format(item["id"]))] + (
                    [b for row in leaflet_row(item) for b in row] if action == "tfda" else []))
            refresh(client, message, text, markup)
        elif action == "open" and item["status"] == "active":
            execute("UPDATE items SET opened_date=? WHERE id=?", (today_tw().isoformat(), item["id"]))
            item = get_item(item["id"], chat_id)
            notice = expired_warning(item) or "已記錄開封日"
            replace(client, message, remember_card(item, saved_text(item)), card_buttons(item))
        elif action == "drop" and item["status"] in ("pending", "active"):
            execute("UPDATE items SET status='removed' WHERE id=?", (item["id"],))
            notice = "已移除"
            replace(client, message, "🗑 已移除：{}".format(item["name"] or "未命名"), buttons(
                [("↩️ 復原", "undo:{}".format(item["id"])), ("📦 回庫存", "list:0")]) if item["status"] == "active" else None)
        else:
            notice = "這筆資料已經處理過了"
    try:
        client.call("answerCallbackQuery", callback_query_id=callback["id"], text=notice[:190], show_alert=notice.startswith("⛔"))
    except (OSError, ValueError):
        pass


def refresh(client, message, text, markup=None):
    try:
        replace(client, message, text, markup)
    except (OSError, ValueError):
        pass


def replace(client, message, text, markup=None):
    body = {"chat_id": message["chat"]["id"], "message_id": message["message_id"], "text": text[:3500]}
    if markup:
        body["reply_markup"] = markup
    client.call("editMessageText", **body)


def daily_text(chat_id, days=REMIND_DAYS):
    today = today_tw().isoformat()
    soon = run_tool(chat_id, "list_expiring", {"days": days})
    low = run_tool(chat_id, "list_low_stock", {})
    lines = []
    for title, rows in (("⛔ 已經過期，請不要食用", [r for r in soon if r["expiry_date"] < today]),
                        ("⏰ 快過期（{} 天內）".format(days), [r for r in soon if r["expiry_date"] >= today])):
        if rows:
            lines.append(title)
            lines += ["・{}　{}（{}）".format(r.get("name", "未命名"), r["expiry_date"], left_text(r["expiry_date"])) for r in rows[:15]]
    if low:
        lines.append("📉 快用完")
        lines += ["・{}　剩 {}".format(r.get("name", "未命名"), r["quantity"]) for r in low[:15]]
    return "\n".join(lines)


MENU_READY = False


def set_menu(client):
    commands = [{"command": name, "description": text} for name, text in COMMANDS]
    try:
        for scope in ("default", "all_private_chats", "all_group_chats"):
            client.call("setMyCommands", commands=commands, scope={"type": scope})
        print("Command menu ready", flush=True)
    except (OSError, ValueError) as exc:
        print("Command menu failed: {}".format(type(exc).__name__), file=sys.stderr, flush=True)


def tick(client, allowed, now=None):
    global MENU_READY
    if not MENU_READY:
        MENU_READY = True
        set_menu(client)
    now = now or now_tw()
    day, clock = now.date().isoformat(), now.strftime("%H:%M")
    for owner in allowed:
        if clock >= REMIND_TIME and not was_sent(owner, "daily", day):
            remind(client, owner, "daily", day, daily_text(owner))
        for med in query("SELECT * FROM meds WHERE owner=?", (owner,)):
            due = datetime.strptime(day + " " + med["time"], "%Y-%m-%d %H:%M")
            key = "med{}@{}".format(med["id"], med["time"])
            if due <= now < due + timedelta(minutes=30) and not was_sent(owner, key, day):
                remind(client, owner, key, day, "💊 該吃藥了：{} {}".format(med["time"], med["name"]),
                       reply_markup=buttons([("✅ 已服用", "taken:{}:{}".format(med["id"], day))]))


def remind(client, owner, key, day, text, **options):
    try:
        if text:
            client.send(owner, text, **options)
    except (OSError, ValueError, HTTPException) as exc:
        print("Reminder failed: {}".format(type(exc).__name__), file=sys.stderr, flush=True)
        if not (isinstance(exc, HTTPError) and exc.code in (400, 403)):
            return
    mark_sent(owner, key, day)


def was_sent(owner, key, day):
    return bool(query("SELECT 1 FROM sent WHERE owner=? AND key=? AND day=?", (owner, key, day)))


def mark_sent(owner, key, day):
    execute("INSERT OR IGNORE INTO sent VALUES (?,?,?)", (owner, key, day))
