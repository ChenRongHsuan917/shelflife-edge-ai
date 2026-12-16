import difflib
import json
import re
import sqlite3
import sys
import unicodedata
from contextlib import closing
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import quote

DB = Path(__file__).with_name("tfda.db")
SKIP = {"製劑原料", "原料藥", "自用製劑原料", "空膠囊"}
FIELDS = ("license_no", "name", "name_en", "ingredients", "indication", "usage", "category", "form", "leaflet_url")

_LICENSE = re.compile(r"(衛\s*[署部]?|[內内]\s*衛)\s*(罕)?\s*(藥|成|菌\s*疫)\s*(陸)?\s*([製裂制襲譽翼輸])\s*[字宇]\s*第?\s*(R\d{5}|\d{6})(?!\d)")
_NUMBER_ONLY = re.compile(r"(?:[字宇]\s*第\s*|第\s*(?=(?:R\d{5}|\d{6})\s*[號号]))(R\d{5}|\d{6})(?!\d)")


def clean(text: Optional[str]) -> str:
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "")).strip()
    return re.sub(r"(?<=[\u4e00-\u9fff)]),\s?", "，", text)


def find_license_no(text: str) -> Optional[str]:
    m = _LICENSE.search(text)
    if not m:
        return None
    head, rare, kind, china, make, number = (re.sub(r"\s", "", g or "") for g in m.groups())
    return f"{head.replace('内', '內')}{rare}{kind}{china}{'輸' if make == '輸' else '製'}字第{number}號"


def name_key(name: str) -> str:
    name = re.sub(r"[\"“”「『][^\"“”」』]{1,8}[\"“”」』]|[(（][^)）]*[)）]", "", clean(name))
    name = re.sub(r"公絲|毫克", "mg", name)
    return re.sub(r"[^\w\u4e00-\u9fff.%]", "", name).lower()


def core_name(name: str) -> str:
    return re.split(r"\d|膜衣|腸溶|持續|緩釋|口服|錠|膠囊|顆粒|糖漿|乳膏|軟膏|眼藥|注射|懸液|內服|液|散|凝膠|貼布", name_key(name))[0]


def leaflet_links(source: Path) -> dict[str, str]:
    links = {}
    for r in json.loads(source.read_text(encoding="utf-8-sig")):
        license_no, url = clean(r["許可證字號"]), (r["仿單圖檔連結"] or "").split(";")[0].strip()
        if "/exportpdf/" in url:
            url = "https://mcp.fda.gov.tw/im_detail_1/" + quote(license_no)
        if url.startswith("https://mcp.fda.gov.tw/"):
            links[license_no] = url
    return links


def build(source: Path, leaflets: Path) -> tuple[int, int]:
    links = leaflet_links(leaflets)
    rows = json.loads(source.read_text(encoding="utf-8-sig"))
    data = {}
    for r in rows:
        if r["藥品類別"] in SKIP or r["註銷狀態"]:
            continue
        name = clean(r["中文品名"])
        data.setdefault(clean(r["許可證字號"]), (
            name, clean(r["英文品名"]), clean((r["主成分略述"] or "").replace(";;", "、")), clean(r["適應症"]),
            clean(r["用法用量"]), clean(r["藥品類別"]), clean(r["劑型"]), name_key(name), core_name(name)))
    temp = DB.with_suffix(".tmp")
    temp.unlink(missing_ok=True)
    with closing(sqlite3.connect(temp)) as conn, conn:
        conn.execute("CREATE TABLE drugs (license_no TEXT PRIMARY KEY, name TEXT, name_en TEXT, ingredients TEXT, indication TEXT,"
                     " usage TEXT, category TEXT, form TEXT, name_key TEXT, core TEXT, leaflet_url TEXT, number TEXT)")
        conn.executemany("INSERT INTO drugs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         [(k, *v, links.get(k, ""), re.search(r"R?\d+", k).group(0)) for k, v in data.items()])
        for column in ("number", "name_key", "core"):
            conn.execute(f"CREATE INDEX i_{column} ON drugs ({column})")
        conn.execute("CREATE TABLE info (updated TEXT)")
        conn.execute("INSERT INTO info VALUES (?)", (date.fromtimestamp(source.stat().st_mtime).isoformat(),))
    temp.replace(DB)
    return len(data), sum(k in links for k in data)


def _rows(sql: str, *args) -> list[dict]:
    if not DB.exists():
        return []
    with closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, args)]


def status() -> Optional[dict]:
    rows = _rows("SELECT (SELECT COUNT(*) FROM drugs) AS drugs, updated FROM info")
    return rows[0] if rows else None


@lru_cache(maxsize=1)
def _updated(_mtime: float) -> str:
    return (status() or {}).get("updated", "")


def source_note() -> str:
    return f"資料來源：食藥署未註銷藥品許可證資料集（{_updated(DB.stat().st_mtime)} 下載）" if DB.exists() else ""


def by_name(name: str) -> tuple[bool, str]:
    key = name_key(name)
    if len(key) < 2:
        return False, ""
    rows = _rows("SELECT ingredients FROM drugs WHERE core=? OR name_key=?", key, key)
    if not rows and key.isascii() and len(key) >= 5:
        rows = _rows("SELECT ingredients FROM drugs WHERE ingredients LIKE ? LIMIT 50", key + "%")
    same = {r["ingredients"] for r in rows}
    is_drug = bool(rows) or bool(re.search(r"藥|錠|膠囊|\d\s*(?:mg|毫克)|阿斯匹[靈林]|普拿疼|伏冒", name, re.IGNORECASE))
    return is_drug, same.pop() if len(same) == 1 else ""


def get(license_no: Optional[str]) -> Optional[dict]:
    rows = _rows("SELECT * FROM drugs WHERE license_no=?", license_no) if license_no else []
    return rows[0] if rows else None


_COMMON = {"SODIUM", "POTASSIUM", "CALCIUM", "MAGNESIUM", "HYDROCHLORIDE", "HYDROCHLORID", "MALEATE", "PHOSPHATE", "SULFATE", "ACETATE", "CITRATE",
           "TABLET", "TABLETS", "CAPSULE", "CAPSULES", "CREAM", "SOLUTION", "INJECTION", "COATED", "SYRUP", "POWDER", "EXTRACT", "EQUIVALENT",
           "ANHYDROUS", "HYDROGEN", "STEARATE", "CELLULOSE", "STARCH", "CHLORIDE",
           "MONOHYDRATE", "DIHYDRATE", "TRIHYDRATE", "MESYLATE", "BESYLATE", "TARTRATE", "FUMARATE", "SUCCINATE", "NITRATE", "BROMIDE",
           "WATER", "ETHANOL", "ALCOHOL", "POWDERED", "MICRONIZED", "GLUCOSE"}


def same_drug(drug: dict, text: str) -> bool:
    text = clean(text).upper()
    if len(drug["core"]) >= 3 and drug["core"].upper() in re.sub(r"\s", "", text):
        return True
    words = set(re.findall(r"[A-Z]{5,}", text))
    items = [set(re.findall(r"[A-Z]{5,}", re.sub(r"\(.*?\)", "", x).upper())) - _COMMON for x in drug["ingredients"].split("、")]
    items = [x for x in items if x]
    found = sum(any(difflib.SequenceMatcher(None, w, o).ratio() >= 0.85 for o in x for w in words) for x in items)
    return bool(items) and found == len(items)


def strength_ok(drug: dict, text: str) -> bool:
    plain = re.sub(r"[\"“”「『][^\"“”」』]{1,8}[\"“”」』]", "", clean(drug["name"]))
    numbers = re.findall(r"\d+(?:\.\d+)?", plain)
    if not numbers:
        return True
    text = re.sub(r"\s", "", clean(text))
    for _ in range(2):
        text = re.sub(r"(?<=\d)[Oo]|[Oo](?=\d)", "0", text)
        text = re.sub(r"[lI|](?=\d)", "1", text)
    if not _STRENGTH.search(text):
        return True
    return all(re.search(rf"(?<![\d.]){re.escape(n)}(?!\.?\d)", text) for n in numbers)


_STRENGTH = re.compile(r"\d(?:mg|毫克|公絲|mcg|µg|微克|g|公克|ml|毫升|公撮|%|iu|單位|meq|毫當量)", re.IGNORECASE)


def consistent(drug: dict, text: str) -> bool:
    return same_drug(drug, text) and strength_ok(drug, text)


def match(text: str, product_name: Optional[str] = None) -> tuple[Optional[dict], str]:
    if not DB.exists():
        return None, ""
    license_no = find_license_no(text)
    number = re.search(r"R?\d+", license_no).group(0) if license_no else (
        m.group(1) if (m := _NUMBER_ONLY.search(text)) else None)
    if number:
        exact = get(license_no)
        if exact and consistent(exact, text):
            return exact, "依許可證字號比對"
        others = [d for d in _rows("SELECT * FROM drugs WHERE number=?", number) if consistent(d, text)]
        if len(others) == 1:
            return others[0], "依許可證號碼和成分比對"
        if exact or others:
            return None, "許可證字號查到的藥和包裝文字對不上，可能是字號讀錯，請重拍字號"
        return None, "食藥署資料裡查不到這個許可證字號，可能是字號讀錯，請重拍字號"
    key = name_key(product_name or "")
    if len(key) >= 3:
        found = _rows("SELECT * FROM drugs WHERE name_key=?", key) or _rows("SELECT * FROM drugs WHERE core=?", core_name(product_name))
        digits = re.sub(r"\s", "", clean(text))
        found = [d for d in found if len(d["core"]) >= 3 and all(n in digits for n in re.findall(r"\d+(?:\.\d+)?", d["name_key"]))]
        if len(found) == 1:
            return found[0], "只依品名比對，請核對許可證字號"
    return None, "沒有拍到許可證字號，請拍有「字第…號」的那一面"


if __name__ == "__main__":
    total, linked = build(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"完成：{total} 種藥品（{linked} 種有官方仿單連結），存到 {DB.name}（{DB.stat().st_size / 1e6:.1f} MB）")
