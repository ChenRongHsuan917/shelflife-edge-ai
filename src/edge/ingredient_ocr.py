import copy
import hashlib
import io
import math
import os
import re
import tarfile
import time
from pathlib import Path

import numpy as np
import paddle
import paddleocr
from ppocr.postprocess import build_post_process

MODEL_NAME = 'en_PP-OCRv4_rec_infer.tar'


def make_english_recognizer(base_recognizer, archive_path):
    archive = archive_path.read_bytes()
    if hashlib.sha256(archive).hexdigest() != 'd5ae153a6fbdacd5776543d3194c4258154ed6f83467d55de1cc345f7dd20322':
        raise ValueError('English model archive checksum mismatch')
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        blobs={Path(m.name).name:tar.extractfile(m).read() for m in tar
               if m.isfile() and Path(m.name).name in {'inference.pdmodel','inference.pdiparams'}}
    cfg=paddle.inference.Config()
    model,params=blobs['inference.pdmodel'],blobs['inference.pdiparams']
    cfg.set_model_buffer(model,len(model),params,len(params))
    cfg.disable_gpu()
    cfg.disable_glog_info()
    cfg.switch_use_feed_fetch_ops(False)
    cfg.set_cpu_math_library_num_threads(int(os.environ.get("OCR_CPU_THREADS", 4)))
    pred=paddle.inference.create_predictor(cfg)
    rec=copy.copy(base_recognizer)
    rec.rec_image_shape=[3,48,320]
    rec.predictor=pred
    rec.input_tensor=pred.get_input_handle(pred.get_input_names()[0])
    rec.output_tensors=[pred.get_output_handle(name) for name in pred.get_output_names()]
    rec.config=cfg
    rec.postprocess_op=build_post_process({'name':'CTCLabelDecode','character_dict_path':
        str(Path(paddleocr.__file__).parent / 'ppocr/utils/en_dict.txt'),'use_space_char':True})
    return rec


drug=re.compile(r'\bIbuprofen\b',re.I)
quantity=re.compile(r'(?<![\w.])(\d+(?:\.\d+)?)\s*(mg)\b',re.I)
number=re.compile(r'\s*(\d+(?:\.\d+)?)\s*')


def center(box):
    x1,y1,x2,y2=box
    return np.array([(x1+x2)/2,(y1+y2)/2])


def direction(row):
    points=np.array(row['polygon'],dtype=float)
    vector=(points[1]-points[0]+points[2]-points[3])/2
    length=np.linalg.norm(vector)
    return vector/length if length else np.array([1.,0.])


def close_on_line(anchor,target):
    box=target['bbox']
    x1,y1,x2,y2=anchor['bbox']
    if x2-x1 < 1.7*(y2-y1):
        return False
    axis=direction(anchor)
    along,across=np.dot(np.array([axis,[-axis[1],axis[0]]]),center(box)-center(anchor['bbox']))
    h=max(y2-y1,4)
    end_axis=direction(target)
    delta=center(box)-center(anchor['bbox'])
    end_cross=np.dot([-end_axis[1],end_axis[0]],delta)
    if np.dot(axis,end_axis) >= math.cos(math.radians(5)):
        across=min(abs(across),abs(end_cross))
    return 0 < along <= 40*h and abs(across) <= max(3,.65*h)


def adjacent(first,second):
    x1,y1,x2,y2=first
    a,b,c,d=second
    h=max(y2-y1,d-b,4)
    return a>=x1 and -2<=a-x2<=h and abs((y1+y2-b-d)/2)<=.5*h


def merged_crop(image,first,second):
    x1,y1,x2,y2=first
    a,b,c,d=second
    return image[max(0,min(y1,b)-2):max(y2,d)+2,max(0,min(x1,a)-2):max(x2,c)+2]


def find_pairs(rows,merged):
    found=[]
    for anchor in rows:
        if not drug.search(anchor['en']) or anchor['score']<.7:
            continue
        options={}
        for row in rows:
            if row['score']<.7 or not close_on_line(anchor,row):
                continue
            match=quantity.fullmatch(row['en'].strip())
            if match:
                options.setdefault(match[1],[]).append([row['id']])
            if number.fullmatch(row['en']):
                for nbr in rows:
                    hit=merged.get((row['id'],nbr['id']))
                    if hit and hit[1]>=.7:
                        delim=quantity.fullmatch(hit[0].strip())
                        if delim and delim[1]==number.fullmatch(row['en'])[1]:
                            options.setdefault(delim[1],[]).append([row['id'],nbr['id']])
        if len(options)==1:
            amount,evidence=next(iter(options.items()))
            found.append({'ingredient':'Ibuprofen','strength':amount+' mg',
                          'source_rows':[anchor['id']]+min(evidence,key=len),'status':'review'})
        elif options:
            found.append({'ingredient':'Ibuprofen','candidates':sorted(options),
                          'source_rows':[anchor['id']],'status':'ambiguous'})
    return found


def enrich_result(rec, image, result, crops, extract_fields, normalize_date):
    started = time.perf_counter()
    rows = result["rows"]
    if not rows:
        result.update(ingredient_pairs=[], date_alternatives=[])
        return
    for row, (label, score) in zip(rows, rec(crops)[0]):
        row.update(en=label, score=float(score))

    jobs = {}
    for anchor in rows:
        if not drug.search(anchor["en"]) or anchor["score"] < .7:
            continue
        for row in rows:
            if not number.fullmatch(row["en"]) or not close_on_line(anchor, row):
                continue
            for neighbor in rows:
                if row is not neighbor and adjacent(row["bbox"], neighbor["bbox"]):
                    key = (row["id"], neighbor["id"])
                    jobs[key] = merged_crop(image, row["bbox"], neighbor["bbox"])
    merged = dict(zip(jobs, rec(list(jobs.values()))[0])) if jobs else {}
    result["ingredient_pairs"] = find_pairs(rows, merged)

    english_rows = [
        {**row, "text": row["en"], "confidence": row["score"]}
        for row in rows if row["en"]
    ]
    english_fields = extract_fields(english_rows)
    result["english_fields"] = english_fields
    date_rows = [
        {**row, "text": row["en"], "confidence": row["score"]}
        if normalize_date(row["en"]) and not normalize_date(row["text"]) else row
        for row in rows if row["text"] or row["en"]
    ]
    bilingual_fields = extract_fields(date_rows)
    dates = []
    for field in ("manufactured", "expiration"):
        sources = {}
        for model, fields in (("paddle_cht", result["fields"]), ("paddle_en", english_fields),
                              ("paddle_bilingual", bilingual_fields)):
            for candidate in fields[field]:
                value = normalize_date(candidate["value"])
                if value:
                    sources.setdefault(value, []).append({
                        "model": model, "row_ids": candidate["row_ids"],
                        "confidence": candidate["confidence"],
                    })
        if sources:
            dates.append({
                "field": field, "status": "ambiguous" if len(sources) > 1 else "review",
                "candidates": [{"value": value, "sources": evidence}
                               for value, evidence in sources.items()],
            })
    result["date_alternatives"] = dates
    for row in rows:
        row["english"] = {"text": row.pop("en"), "confidence": row.pop("score")}
    extra_ms = (time.perf_counter() - started) * 1000
    result["stage_ms"]["rec_english"] = extra_ms
    result["elapsed_ms"] += extra_ms
