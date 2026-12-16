import os
from datetime import date
from pathlib import Path
import re
import statistics
import subprocess
import time
import unicodedata

import cv2
import numpy as np
from paddleocr import PaddleOCR
from paddleocr import paddleocr as paddle_api
from tools.infer.predict_system import sorted_boxes
from tools.infer.utility import get_rotate_crop_image

ROOT = Path(__file__).resolve().parent
FIELD_PATTERNS = {
    "product_name": r"藥品名稱|品\s*名(?:\s*NAME\b)?|產品名稱|\b(?:PRODUCT|DRUG)\s+NAME\b|(?<![A-Z])NAME\b",
    "ingredients": r"有效成分(?:及含量)?|主成分|成\s*[分份](?:\s*INGREDIENTS?\b)?|INGREDIENTS?\b",
    "allergens": r"過敏原(?:資訊|訊息|警語)?|致敏物質|\bALLERGENS?(?:\s+(?:INFORMATION|WARNING))?\b|\bMAY CONTAIN\b",
    "interactions": r"(?:藥物)?交互作用|相互作用|\b(?:DRUG\s+)?INTERACTIONS?\b",
    "strength": r"(?<![\d.])\d+(?:\.\d+)?\s*(?:mcg|μg|µg|mg|g|mL|IU|毫克|微克)(?![A-Z])",
    "net_content": r"(?:內\s*)?容\s*量|淨\s*(?:重|含量)|\bNET\s+(?:WT\.?|WEIGHT|CONTENTS?)",
    "expiration": r"有效日[期日]?|有效期限|效期|EXP(?:IRY|IRATION)?(?![A-Z])",
    "manufactured": r"製造日期|M[FG]D\b|NFD\b",
    "lot": r"製造批號|批號|LOT(?![A-Z])|BATCH(?![A-Z])",
    "license": r"(?:衛署|衛部)(?:藥製|藥輸|藥陸輸|成製|成輸)字(?:第)?\s*\d{6}\s*號",
}
EXPIRY_LABEL = re.compile(r"有效|效期|到期|賞味|\bEXP", re.I)
DATE_PATTERN = re.compile(
    r"(?<![\d./-])((?:19|20)\d{2})(?:\s*[./-]\s*(\d{1,2})"
    r"(?:\s*[./-]\s*(\d{1,2}))?|(\d{2})(\d{2})?)(?![\d./-])"
)


def normalize_date(raw):
    match = DATE_PATTERN.fullmatch(raw.strip().rstrip(".。"))
    if not match:
        return None
    year, month, day, compact_month, compact_day = match.groups()
    year, month = int(year), int(month or compact_month)
    day = day or compact_day
    try:
        value = date(year, month, int(day or 1))
    except ValueError:
        return None
    return value.isoformat() if day else value.strftime("%Y-%m")


def reread_expiry_line(image, result, english):
    if result["fields"]["expiration"] or any(entry["field"] == "expiration" for entry in result["date_alternatives"]):
        return
    for label in result["rows"]:
        text = unicodedata.normalize("NFKC", label["text"])
        if not label["kept"] or not EXPIRY_LABEL.search(text) or re.search(r"製造|見|如|標示|所示", text):
            continue
        left, top, right, bottom = label["bbox"]
        height = max(bottom - top, 1)
        line = [row for row in result["rows"] if row is not label and row["bbox"][0] >= left
                and abs(sum(row["bbox"][1::2]) - top - bottom) <= height]
        stop = min([row["bbox"][0] for row in line if re.search(r"[\u4e00-\u9fffA-Za-z]{2}", row["text"])
                    and row["bbox"][0] > right] + [right + 10 * height])
        margin = height // 6
        crop = image[max(top - margin, 0):bottom + margin, left:stop]
        if crop.shape[1] < 3 * height:
            continue
        reads = english([crop, cv2.GaussianBlur(crop, (0, 0), max(height / 35, 0.8))])[0]
        dates = [[normalize_date(match.group()) for match in DATE_PATTERN.finditer(read)] for read, _ in reads]
        score = min(float(score) for _, score in reads)
        if len(dates[0]) != 1 or dates[0] != dates[1] or len(dates[0][0] or "") != 10 or score < 0.8:
            continue
        value = dates[0][0]
        for row in line:
            if row["bbox"][0] < stop and not re.search(r"[\u4e00-\u9fffA-Za-z]{2}", row["text"]):
                row["kept"] = False
        label.update(text="有效日期:" + value, confidence=score)
        result["fields"]["expiration"].append({"value": value, "confidence": score, "status": "review",
                                                "row_ids": [label["id"]], "source": "line_reread"})
        result["text"] = "\n".join(row["text"] for row in result["rows"] if row["kept"])
        return


def retry_labeled_dates(image, result):
    for field in ("expiration", "manufactured"):
        alternatives = result.get("date_alternatives", [])
        if any(entry["field"] == field for entry in alternatives) or result["fields"][field]:
            continue
        label = next((row for row in result["rows"] if row["confidence"] >= 0.55
                      and re.fullmatch(FIELD_PATTERNS[field], row["text"].strip(" ：:"), re.I)), None)
        if label is None:
            continue
        _, top, right, bottom = label["bbox"]
        height = max(bottom - top, 1)
        patch = image[max(top - 2 * height, 0):bottom + height, right:right + 18 * height]
        if not patch.size:
            continue
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        gray = cv2.resize(gray, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        try:
            completed = subprocess.run(
                ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "7", "-c",
                 "tessedit_char_whitelist=0123456789./-"],
                input=cv2.imencode(".png", binary)[1].tobytes(), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=6, check=True,
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            )
        except (OSError, subprocess.SubprocessError):
            continue
        raw = completed.stdout.decode("utf-8").strip()
        value = normalize_date(raw)
        if value and len(value) == 10:
            result["fields"][field].append({"value": value, "confidence": 0.45,
                                            "status": "review", "row_ids": [label["id"]],
                                            "source": "tesseract_label_crop"})


def nearby_value(rows, index):
    x1, y1, x2, y2 = rows[index]["bbox"]
    height = max(y2 - y1, 1)
    matches = []
    for candidate in rows:
        if candidate is rows[index]:
            continue
        left, top, right, bottom = candidate["bbox"]
        offset = abs(top + bottom - y1 - y2)
        if right > x2 and left >= x1 and -height <= left - x2 <= 8 * height and offset <= height * 1.3:
            matches.append((max(left - x2, 0) + offset, candidate))
    return min(matches, key=lambda match: match[0])[1] if matches else None


def join_split_labels(rows):
    joined = list(rows)
    for index, row in enumerate(rows):
        first = unicodedata.normalize("NFKC", row["text"]).strip()
        if first not in {"品", "成"}:
            continue
        neighbor = nearby_value(rows, index)
        expected = "名" if first == "品" else "分"
        if neighbor and neighbor["text"].strip().startswith(expected):
            x1, y1, _, y2 = row["bbox"]
            _, top, right, bottom = neighbor["bbox"]
            joined.append({**row, "text": first + neighbor["text"].strip(),
                           "bbox": [x1, min(y1, top), right, max(y2, bottom)],
                           "confidence": min(row["confidence"], neighbor["confidence"]),
                           "label_ids": [row["id"], neighbor["id"]]})
    return joined


def ingredient_continuations(rows, first):
    x1, y1, x2, bottom = first["bbox"]
    height = max(bottom - y1, 1)
    width = x2 - x1
    if width < 3 * height:
        return []
    continuations = []
    for row in sorted(rows, key=lambda item: item["bbox"][1]):
        left, top, right, row_bottom = row["bbox"]
        if top < bottom - height * 0.2 or abs(left - x1) > height * 0.8:
            continue
        if top - bottom > height * 0.8 or len(continuations) == 5:
            break
        text = unicodedata.normalize("NFKC", row["text"]).strip()
        if (right - left < 2 * height or row["confidence"] < 0.45
                or not re.search(r"[\u4e00-\u9fff]", text)
                or any(re.search(pattern, text, re.I) for field, pattern in FIELD_PATTERNS.items()
                       if field != "strength")):
            break
        continuations.append((row, text))
        bottom = row_bottom
    return continuations


def extract_fields(rows, threshold=0.65):
    rows = join_split_labels(rows)
    fields = {field: [] for field in FIELD_PATTERNS}
    for index, row in enumerate(rows):
        text = unicodedata.normalize("NFKC", row["text"])
        uncertain_ingredient_label = bool(re.fullmatch(r"成\s*[一二三丨|·-]\s*[分份]", text.strip()))
        for field, pattern in FIELD_PATTERNS.items():
            if field == "ingredients" and uncertain_ingredient_label:
                pattern = r"^.*$"
            for match in re.finditer(pattern, text, re.IGNORECASE):
                source = row
                value = match.group()
                if field not in {"strength", "license"}:
                    tail = text[match.end():].lstrip(" :：#")
                    if field == "allergens" and re.search(r"(?:含有?|包含).+", text[:match.start()]):
                        tail = text.strip("※ *")
                    elif not tail:
                        source = nearby_value(rows, index) or row
                        if source is not row:
                            tail = unicodedata.normalize("NFKC", source["text"]).strip()
                    if field in {"expiration", "manufactured"}:
                        value = normalize_date(tail)
                    elif field == "lot":
                        value = tail if re.fullmatch(r"[A-Z0-9][A-Z0-9-]{2,19}", tail, re.I) else None
                    elif field == "net_content":
                        tail = re.sub(r"(?<=克)\s*士\s*(?=\d+(?:\.\d+)?\s*%)", "±", tail)
                        value = tail if re.match(r"\d+(?:\.\d+)?\s*(?:公克|克|公斤|毫升|(?:kg|g|ml|oz)\b)", tail, re.I) else None
                    else:
                        value = tail
                    if field == "ingredients" and uncertain_ingredient_label:
                        clean = []
                        for part in re.split(r"[、,]", tail):
                            part = part.strip()
                            if not re.fullmatch(r"[\u4e00-\u9fff]{1,12}", part):
                                break
                            clean.append(part)
                        value = "、".join(clean) + "（部分）" if len(clean) >= 2 else None
                if value:
                    evidence = [row, source]
                    if field == "ingredients" and source is not row and not uncertain_ingredient_label:
                        for continuation, fragment in ingredient_continuations(rows, source):
                            value += fragment
                            evidence.append(continuation)
                    confidence = min(item["confidence"] for item in evidence)
                    requires_review = (
                        field in {"expiration", "manufactured", "lot", "license", "strength"}
                        or confidence < threshold
                    )
                    fields[field].append({
                        "value": value, "confidence": confidence,
                        "status": "review" if requires_review else "candidate",
                        "row_ids": sorted({row_id for item in evidence
                                           for row_id in item.get("label_ids", [item["id"]])}),
                    })
    for candidates in fields.values():
        if len({entry["value"] for entry in candidates}) > 1:
            for entry in candidates:
                entry["status"] = "review"
    return fields


def make_engine():
    side = min(2048, int(os.environ.get("OCR_DET_LIMIT", 2048)))
    cache = Path(paddle_api.BASE_DIR) / "whl"
    dirs = {
        "det_model_dir": cache / "det/ml/Multilingual_PP-OCRv3_det_infer",
        "rec_model_dir": cache / "rec/chinese_cht/chinese_cht_PP-OCRv3_rec_infer",
        "cls_model_dir": cache / "cls/ch_ppocr_mobile_v2.0_cls_infer",
    }
    for path in dirs.values():
        if not all((path / filename).is_file()
                   for filename in ("inference.pdmodel", "inference.pdiparams")):
            raise FileNotFoundError(f"Missing installed PaddleOCR model: {path}")
    engine = PaddleOCR(
        lang="chinese_cht", ocr_version="PP-OCRv3", use_gpu=False, show_log=False,
        use_angle_cls=True, det_limit_side_len=side, det_limit_type="max",
        cpu_threads=int(os.environ.get("OCR_CPU_THREADS", 10)),
        rec_batch_num=int(os.environ.get("OCR_REC_BATCH_SIZE", 6)),
        det_db_thresh=0.2, det_db_box_thresh=0.3, det_db_unclip_ratio=1.5,
        drop_score=0.1, **{name: str(path) for name, path in dirs.items()},
    )
    engine.text_recognizer.rec_image_shape[1] = 32
    return engine


def make_english_engine(engine):
    from ingredient_ocr import MODEL_NAME, make_english_recognizer

    return make_english_recognizer(engine.text_recognizer, ROOT / "models" / MODEL_NAME)


def recognize(engine, image, english=None):
    start = time.perf_counter()
    height, width = image.shape[:2]
    working = cv2.resize(image, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    boxes, det_time = engine.text_detector(working)
    boxes = sorted_boxes(boxes) if boxes is not None and len(boxes) else []
    crops = [get_rotate_crop_image(working, box.copy()) for box in boxes]
    cls_time = rec_time = 0
    recognized = []
    if crops:
        crops, _, cls_time = engine.text_classifier(crops)
        recognized, rec_time = engine.text_recognizer(crops)
    elapsed_ms = (time.perf_counter() - start) * 1000
    rows = []
    for idx, (box, (label, score)) in enumerate(zip(boxes, recognized), 1):
        points = np.rint(box / [working.shape[1] / width, working.shape[0] / height]).astype(int)
        points = np.clip(points, [0, 0], [width - 1, height - 1])
        rows.append({
            "id": idx, "text": label, "confidence": float(score),
            "bbox": [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()],
            "polygon": points.tolist(), "kept": bool(score >= engine.drop_score and label),
        })
    kept = [row for row in rows if row["kept"]]
    result = {
        "backend": "paddleocr", "elapsed_ms": elapsed_ms,
        "stage_ms": {"det": det_time * 1000, "cls": cls_time * 1000, "rec": rec_time * 1000},
        "detected": len(boxes), "kept": len(kept), "rows": rows,
        "confidence": statistics.mean(row["confidence"] for row in kept) if kept else None,
        "text": "\n".join(row["text"] for row in kept), "fields": extract_fields(kept),
    }
    if english is not None:
        from ingredient_ocr import enrich_result

        enrich_result(english, image, result, crops, extract_fields, normalize_date)
        reread_expiry_line(image, result, english)
        retry_labeled_dates(image, result)
    return result
