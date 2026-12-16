import os
import statistics
import time

import requests

SERVER = os.environ.get("SHELFLIFE_SERVER", "http://127.0.0.1:8000")
HEADERS = {"X-API-Key": os.environ.get("SHELFLIFE_API_KEY", "")}

REAL_DRUG_1 = """包裝原文
產品名稱
斯巴達止咳錠
錠劑
54
錠
或分
咖份量
日量9銃中含
Dihydrocodeine
Phosphate
30mg
aMethylephearine
ydrchloride
75mg
Noscapine
45mg
euaifenesin
300mg
Chorpheniramine
Maleate
12mg.
Anbydrous
Caffeine
50mg.
ophiopogon
Rot
Extract
嘜門冬提
取物
300m8
ophiopoon
Rot
慶門冬
1500m
用法
用量
成人
15歲或以)
1次3絨
12歲14歲
：1次2銃
1天最多3次.
請靈量避開空腹時服用
服用
間隔4小時以
適應痘
正、
化瘞
Ep
Date
2030
4
Lot
D613
N
R
處方藥物
P.M.O."""

REAL_DRUG_2 = """包裝原文
有致成分及言量（每銃會
buprofen
40omg
由
其他成分證形劑
Microe/staline
Cellulose
101
con
Starch
Primojal
Pregelatinized
Starch
入HiSi
(iicon
DioxideJ
Magnesim
Stearate
New
Coccin
Strawberry
Favor
Sodium
Saccharin
用(應痘）
(T僮用放成人解熱下列疾憲及痘狀之消炎
鎮痛
慢性風濕關節炎
關節痛及關節炎
神經痛及神
經炎青腰痛
手術及外傷後之消炎
小鎮痛
不得使用族鞋
1曾因本藥成分引起過敏的人。2目前有消化性潰瘍丶出血或穿孔的人°曾因使用非類圖醇消炎藥導
致腸胃道出血或拳孔的人。具反霾發作之消化性漬瘍或出血病史的人。3.嚴重出血傾向包括嘔吐時
出血一通便出血丶血便或黑便)·4.嚴重肝裹竭。5.嚴重腎衰竭·6.服用阿斯匹林(aspiin/或其他非類
固醇消炎藥之後曾發生氣喘、壽麻疹或其他過敏反應的人。7進行冠狀動服繞道手術之後14天內
年齡
一3
朋琺翔童
次數
成人
1
日3次服用.每日最高劑量蒸200ma
電子仿單
醫師藥師藥劑生指示藥品
掃此
維條碼
04-26872345
本藥應置菸小兒伸手不及處
。使用前請詳閱說明書
衛署藥裂字第039277號
30C以手避光儲存°請在有效期間內使用
本藥適藥害救濟制度"""

REAL_FOOD_1 = """杜倫先生
黑糖丸
品
名
成三分
麥芽糖、糯米粉、水、Z醯
12二酸二澱粉、黑糖、脂
肪酸甘油醋
可粉
傷碳
酸鈉、香料已三烯酸防麽
劑
棕柜油
小量豆粉
x此產品內含大豆之過敏原
內容量
2075%×157
保存方法
須常溫保存
地合灣
營養標示
每一份量
20公克
本包裝含
1份
每份
100公克
熱量
62
大卡
大卡
313
蛋白質
03
公克
公克
16
脂肪
05
公克
公克
23
飽和脂肪
02
0:9
公克
公克
反式脂肪
0.0
公克
公克
0:0
碳水化合物
公克
143
公克
76
糖
434
公克
87
公克
鈉
16
毫克
3
毫克
I
花蓮好食
花頭市中維路23號
型
河
20261225
青效
明"""

TYPED_COOKIE = """品名：義美杏仁巧克力酥片(黑可可)
成分：麵粉、蔗糖、植物油(棕櫚油
、完全氫化棕櫚仁油、乳化
劑(脂肪酸山梨醇酐酯、脂肪
酸丙二醇酯)、抗氧化劑(混
和濃縮生育醇))、奶粉、可可
粉、杏仁、乳糖、乳清粉、
大豆卵磷脂、膨脹劑(碳酸氫
銨、碳酸氫鈉)、可可膏、香
料、食鹽。
過敏原資訊：含麩質的穀物、奶類、
堅果類、大豆類
淨重：140公克
保存期限(未開封)：一年
有效日期：請見標示(西元年/月/日)
原產地：台灣
本產品為高品質巧克力餅乾製品，溫度高於28℃時，可能會有
融化或餅體鬆散現象，屬正常現象請安心食用
營養標示
每一份量35公克
本包裝含 4份
每份 每100公克
熱量 178大卡 507大卡
蛋白質 2.9公克 8.3公克
脂肪 8.5公克 24.4公克
碳水化合物 22.3公克 63.6公克
鈉 80.5毫克 230毫克"""

TYPED_CANDY = """OPEN
密封拉鍊袋 可重複開啟
VALDA
樺達硬喉糖
舒暢潤喉 保持清新
樺達擁有百年薄荷工藝
能舒暢潤喉,讓你隨時隨地保持清新
營養標示
每一份量3.8公克
本包裝含10份
每份 每日參考值
百分比
熱量 15大卡 1%
碳水化合物 3.8公克 1%
品名：樺達硬喉糖-超涼薄荷口味
成分：蔗糖、葡萄糖漿、天然食用
色素紅花黃、l-薄荷腦、香草香料
桉葉油精、香料、食用藍色一號。
淨重：38公克
進口商：天工生技股份有限公司
地址：台北市南京東路三段70號4樓
原產地：馬來西亞
製造廠：Sri Nona Food Manufacturing Sdn. Bhd.
注意事項：請儲存於陰涼乾燥處
樺達是iNova之註冊商標。
消費者服務專線0800-095-555
IVMT/F10P/TW2 A7170
9314057013588
Lot no./MFG date:
批號/生產日期
Exp date:
有效日期
(日/月/西元年)
241225 B
24/12/2025
24/12/2027"""

TYPED_MILK = """隨機任一款贈送
10款
開袋送
角落小夥伴
壓克力鑰匙圈
含80%牛奶成分
含有豐富鈣質
有助於維持骨骼、牙齒的正常發育與健康
採用紐西蘭
高級乳源
品名：角落小夥伴 牛奶片-壓克力鑰匙圈
成分：奶粉、砂糖、硬脂酸鎂、二氧化矽‧內容量：20公克‧保存期
限(未開封)：2年‧保存方法：請保存於28℃以下陰涼乾燥處‧有效
日期：標示於外包裝‧注意事項：1.三歲以下幼童請於成人監護下
食用 2.開封後請儘速食用完畢‧過敏原資訊：本產品含有牛奶‧原
產地：台灣
贈品名稱：角落小夥伴 壓克力鑰匙圈
主要材質：壓克力、金屬‧尺寸：約50X50mm‧數
量：1入‧製造日期：2025/11/1‧委製商：正和製藥股份有限
公司‧進口商：大昭製藥生物科技股份有限公司‧地址：台南
市官田區建業路7號‧電話：06-6992913‧原產地：中
國‧使用方法：供裝飾使用
營養標示
每一份量1公克
本包裝含20份
注意事項
1.贈品請勿吞食，建議由成人陪同監督使用 2.不得接
觸火源 3.本贈品非供14歲以下兒童或幼兒玩耍使用
開袋若有缺件，請聯繫服務電話06-6529311
正和製藥股份有限公司
4711436783707
奶素可食
©2026 San-X Co., Ltd. All Rights Reserved.
有效20280428"""

DATE_CASES = [
    (REAL_DRUG_1, "2030-04-30", None),
    (REAL_DRUG_2, None, None),
    (REAL_FOOD_1, "2026-12-25", None),
    (TYPED_COOKIE, None, None),
    (TYPED_CANDY, "2027-12-24", None),
    (TYPED_CANDY.replace("24/12/2027", "24/12/202"), None, None),
    (TYPED_MILK, "2028-04-28", None),
    ("EXP 05/11/2027 (DD/MM/YYYY)", "2027-11-05", None),
    ("製造日期 2026/01/10 有效日期 115.O7.2l", "2026-07-21", None),
    ("MFG:2026.05.12 EXP:2O28.O5.11", "2028-05-11", None),
    ("有效日期:115/1O/O3 製造日期:114/1O/O3", "2026-10-03", None),
    ("保存期限 2027年1月", "2027-01-31", None),
    ("開封後須冷藏,請於3個月內使用完畢 有效期限 2027.08.15", "2027-08-15", 90),
    ("EXP 2027-l2-O9 LOT A1234", "2027-12-09", None),
    ("製造日期:2026.11.30 保存期限:1年", "2027-11-30", None),
    ("光泉鮮乳 936ml 有效日期 2O26.12.2O 開封後請冷藏並於4天內飲用完畢", "2026-12-20", 4),
]


def post(path, body):
    start = time.perf_counter()
    r = requests.post(SERVER + path, json=body, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.json(), time.perf_counter() - start


def percentile(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))]


if __name__ == "__main__":
    print("Server：", requests.get(SERVER + "/health", timeout=5).json())
    post("/v1/ocr/refine", {"ocr_text": "預熱", "ocr_confidence": 0.5})

    print("\n=== 1. 日期正規化正確率 ===")
    correct, latencies = 0, []
    for text, want_date, want_after in DATE_CASES:
        ans, sec = post("/v1/ocr/refine", {"ocr_text": text, "ocr_confidence": 0.6})
        latencies.append(sec)
        ok = ans["expiry_date"] == want_date and ans["after_open_days"] == want_after
        correct += ok
        mark = "✔" if ok else "✘"
        print("{} {:.2f}s {} → {} / {}（正確：{} / {}）".format(
            mark, sec, " ".join(text.split())[:60], ans["expiry_date"], ans["after_open_days"], want_date, want_after))
    print("正確率：{}/{} = {:.1%}".format(correct, len(DATE_CASES), correct / len(DATE_CASES)))

    print("\n=== 2. 一致性（同一題問 5 次） ===")
    text = DATE_CASES[0][0]
    answers = set()
    for _ in range(5):
        ans, sec = post("/v1/ocr/refine", {"ocr_text": text, "ocr_confidence": 0.6})
        latencies.append(sec)
        answers.add((ans["expiry_date"], ans["after_open_days"]))
    print("5 次得到 {} 種答案：{}".format(len(answers), answers))

    print("\n=== 3. 延遲（共 {} 次請求） ===".format(len(latencies)))
    print("P50 = {:.2f} 秒，P95 = {:.2f} 秒，平均 = {:.2f} 秒".format(
        percentile(latencies, 50), percentile(latencies, 95), statistics.mean(latencies)))

    print("\n=== 4. 上傳量 ===")
    body_bytes = len(str({"ocr_text": DATE_CASES[0][0], "ocr_confidence": 0.6}).encode("utf-8"))
    print("每次請求約 {} bytes 的文字（對照：上傳一張手機照片約 2–4 MB）".format(body_bytes))
