import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path[:0] = [str(SRC / "edge"), str(SRC / "server")]
os.environ["SHELFLIFE_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ.setdefault("SHELFLIFE_API_KEY", "test")
os.environ.pop("SHELFLIFE_SERVER", None)

import app
import shelflife_bot as bot
import telegram_ocr

SHOULD_WARN = [
    ("雞蛋過敏", "成分：麵粉、砂糖、蛋、奶油"),
    ("蛋過敏", "成分：麵粉、砂糖、液蛋"),
    ("蛋過敏", "成分：砂糖、蛋白、香料"),
    ("蛋過敏", "牛奶蛋、堅果類"),
    ("蛋過敏", "砂糖、蛋白\n淨重：100公克"),
    ("蛋過敏", "過敏原資訊：本產品含有蛋類及其製品"),
    ("蛋過敏", "成分：雞蛋白、砂糖"),
    ("海鮮過敏", "成分：鮪魚、大豆油、食鹽"),
    ("海鮮過敏", "成分：花枝、食鹽"),
    ("海鮮過敏", "成分：蝦、食鹽"),
    ("魚過敏", "成分：柴魚、食鹽"),
    ("貝類過敏", "成分：干貝、食鹽"),
    ("大豆過敏", "成分：味噌、白米"),
    ("牛奶過敏", "過敏原資訊：本產品含有奶類"),
    ("牛奶過敏", "不含防腐劑 成分：奶粉、砂糖"),
    ("牛奶過敏", "不含防腐劑成分：奶粉、砂糖"),
    ("麩質過敏", "奶油(不含鹽)、麵粉、砂糖"),
    ("大豆過敏", "本產品不含花生但含有大豆"),
]
SHOULD_NOT_WARN = [
    ("蛋過敏", "營養標示 蛋白質 2.9公克"),
    ("蛋過敏", "營養標示\n蛋白\n質\n2.9公克"),
    ("蛋過敏", "成分：乳清蛋白、大豆蛋白、蛋白酶"),
    ("蛋過敏", "營養標示\n蛋白置\n2.9公克"),
    ("蛋過敏", "營養標示\n蛋自督\n2.9公克"),
    ("蛋過敏", "贈品：扭蛋玩具"),
    ("蛋過敏", "本產品不含蛋"),
    ("魚過敏", "成分：魚腥草、甘草"),
    ("魚過敏", "地址：南投縣魚池鄉"),
    ("牛奶過敏", "本產品不含花生、牛奶、蛋"),
    ("花生過敏", "本產品不含花生、 牛奶"),
    ("蟹過敏", "成分：鮪魚、食鹽"),
]


class Client:
    def __init__(self, error=None):
        self.error, self.sent = error, []

    def send(self, chat_id, text, **options):
        if self.error:
            raise self.error
        self.sent.append((chat_id, text))

    def call(self, method, **body):
        return {}


class RuleTests(unittest.TestCase):
    def test_conflicts_are_found(self):
        for restriction, text in SHOULD_WARN:
            with self.subTest(restriction=restriction, text=text):
                self.assertEqual(bot.local_rules([restriction], text)[1], "avoid")
                self.assertTrue(app.find_allergens(text, [restriction]))

    def test_no_false_alarm(self):
        for restriction, text in SHOULD_NOT_WARN:
            with self.subTest(restriction=restriction, text=text):
                self.assertEqual(bot.local_rules([restriction], text), ([], None))
                self.assertEqual(app.find_allergens(text, [restriction]), [])

    def test_patterns_match_on_both_sides(self):
        rules = {rule["allergen"]: rule["pattern"] for rule in bot.load_rules() if rule.get("pattern")}
        self.assertEqual(rules["蛋"], app._PATTERNS["蛋"].pattern)
        self.assertEqual(rules["魚類"], app._PATTERNS["魚"].pattern)
        self.assertEqual(bot.NEGATED.pattern, app.NEGATED.pattern)

    def test_vegetarian_egg(self):
        self.assertTrue(app.find_diet("成分：麵粉、蛋", ["奶素"]))
        self.assertFalse(app.find_diet("成分：麵粉、蛋", ["蛋奶素"]))
        self.assertFalse(app.find_diet("成分：大豆蛋白粉", ["全素"]))


class StockTests(unittest.TestCase):
    def add(self, owner, name, text):
        bot.execute("INSERT INTO items (owner,status,name,expiry_date,label_text,label_info,route,created_at)"
                    " VALUES (?,'active',?,'2099-01-01',?,?,'medium','2026-12-15')",
                    (owner, name, text, json.dumps({"ocr": 0.95})))

    def test_every_item_is_checked(self):
        bot.set_diet(10, "花生過敏")
        for number in range(60):
            self.add(10, "花生糖{}".format(number), "成分：花生、糖")
        answer = bot.scan_stock(10, "庫存有什麼不能吃的")[0]
        self.assertEqual(sum(line.startswith("・") for line in answer.splitlines()), 60)

    def test_fish_is_not_reported_as_clear(self):
        bot.set_diet(11, "海鮮過敏")
        self.add(11, "鮪魚罐頭", "成分：鮪魚、大豆油、食鹽、水")
        self.assertIn("不建議", bot.scan_stock(11, "庫存有什麼不能吃的")[0])


class QuestionTests(unittest.TestCase):
    def test_contains_questions(self):
        cases = {
            "有沒有含蛋的東西": "蛋", "有沒有含魚的東西": "魚", "有沒有含蝦的": "蝦", "有沒有加蛋的餅乾": "蛋",
            "有沒有包含蛋的東西": "蛋", "有沒有含有蛋": "蛋", "哪些有加牛奶": "牛奶", "有沒有含蛋類的東西": "蛋",
            "有沒有含奶製品的東西": "奶類", "有沒有含花生的東西": "花生", "庫存有含蛋的嗎": "蛋", "哪些東西有蛋": "蛋",
        }
        for question, word in cases.items():
            with self.subTest(question=question):
                self.assertEqual(bot.parse_scan(question), ([], word))

    def test_other_questions_are_not_scans(self):
        for question in ("有什麼快過期", "有沒有感冒藥", "家裡還有什麼", "家裡有沒有牛奶", "牛奶還有幾瓶", "有沒有含蛋白質的東西"):
            with self.subTest(question=question):
                self.assertIsNone(bot.parse_scan(question))

    def test_answers(self):
        for name, text in (("鮪魚罐頭", "成分：鮪魚、食鹽、水"), ("蛋捲", "成分：麵粉、砂糖、蛋、奶油\n蛋白質 5公克"),
                           ("蘇打餅", "成分：麵粉、食鹽\n蛋白質 5公克")):
            bot.execute("INSERT INTO items (owner,status,name,expiry_date,label_text,label_info,route,created_at)"
                        " VALUES (30,'active',?,'2099-01-01',?,?,'medium','2026-12-15')",
                        (name, text, json.dumps({"ocr": 0.95})))
        self.assertIn("含有蛋的品項\n・蛋捲", bot.scan_stock(30, "有沒有含蛋的東西")[0])
        self.assertIn("含有海鮮的品項\n・鮪魚罐頭", bot.scan_stock(30, "有沒有含海鮮的東西")[0])
        self.assertIn("有「蛋」", bot.item_contains(30, "蛋捲有沒有含蛋")[0])
        self.assertIn("沒有看到蛋", bot.item_contains(30, "蘇打餅有沒有含蛋")[0])
        with patch.object(bot, "call_server", side_effect=AssertionError("不應該問 LLM")):
            for question, expected in (("有沒有含蛋的東西", "・蛋捲"), ("蘇打餅有沒有含蛋", "蘇打餅：拍到的包裝文字裡沒有看到蛋"),
                                       ("蛋捲有沒有含花生", "蛋捲：拍到的包裝文字裡沒有看到花生"), ("有沒有含蛋", "・蛋捲"),
                                       ("家裡有蛋嗎", "・蛋捲"), ("庫存有含蛋的嗎", "・蛋捲")):
                with self.subTest(question=question):
                    client = Client()
                    bot.send_answer(client, 30, question, {})
                    self.assertIn(expected, client.sent[0][1])
        self.assertEqual(bot.local_rules(["不吃海鮮"], "成分：鮪魚、食鹽")[1], "avoid")


class StockQuestionTests(unittest.TestCase):
    def setUp(self):
        bot.execute("DELETE FROM items WHERE owner=40")
        for name, expiry, quantity, text in (
                ("鮮乳", "2099-01-01", "2 瓶", "成分：生乳"), ("蛋捲", "2099-02-01", None, "成分：麵粉、砂糖、蛋、奶油"),
                ("斯巴達止咳錠", "2099-03-01", "6 錠", "指示藥品\n適應症：鎮咳、感冒")):
            bot.execute("INSERT INTO items (owner,status,name,expiry_date,quantity,label_text,label_info,route,created_at)"
                        " VALUES (40,'active',?,?,?,?,?,'medium','2026-12-15')",
                        (name, expiry, quantity, text, json.dumps({"ocr": 0.95})))

    def ask(self, question):
        client = Client()
        with patch.object(bot, "call_server", side_effect=AssertionError("不應該問 LLM")):
            bot.send_answer(client, 40, question, {})
        return client.sent[0][1]

    def test_list_everything(self):
        for question in ("家裡還有什麼", "家裡有什麼東西", "庫存有什麼", "列出所有庫存", "我存了哪些東西", "冰箱裡有東西嗎？"):
            with self.subTest(question=question):
                answer = self.ask(question)
                for name in ("鮮乳", "蛋捲", "斯巴達止咳錠"):
                    self.assertIn(name, answer)

    def test_food_and_medicine(self):
        self.assertNotIn("鮮乳", self.ask("家裡有什麼藥"))
        self.assertIn("斯巴達止咳錠", self.ask("家裡有什麼藥"))
        self.assertNotIn("斯巴達止咳錠", self.ask("冰箱裡有哪些食物"))

    def test_one_item(self):
        for question, expected in (("家裡有沒有牛奶", "・鮮乳"), ("還有牛奶嗎", "・鮮乳"), ("有沒有止咳錠", "・斯巴達止咳錠"),
                                   ("有沒有感冒藥", "・斯巴達止咳錠"), ("家裡有沒有優格", "沒有找到「優格」"), ("家裡有蛋嗎", "・蛋捲")):
            with self.subTest(question=question):
                self.assertIn(expected, self.ask(question))
        self.assertIn("奶類成分的品項，過敏請注意\n・蛋捲", self.ask("家裡有沒有牛奶"))

    def test_strange_input_does_not_hang(self):
        for text in ("我" * 300, "家裡" + "還" * 298, "請問" * 150, "有沒有" + "牛" * 297, " " * 299 + "x", "列出" + "我的" * 149,
                     "列出" + "我的" * 18, "還" * 39, "家裡有" + "嗎" * 30):
            started = time.time()
            bot.ask_stock(40, text)
            self.assertLess(time.time() - started, 0.5)

    def test_other_questions_are_left_alone(self):
        for question in ("什麼快用完", "有什麼快過期", "今天的藥吃了嗎", "止咳錠有什麼副作用", "止咳錠有副作用嗎", "有什麼藥可以吃",
                         "今天有什麼藥", "有沒有快過期的東西", "庫存有什麼不能吃的", "有沒有含蛋的東西", "有沒有優惠", "牛奶還有幾瓶"):
            with self.subTest(question=question):
                self.assertIsNone(bot.ask_stock(40, question))


class LabelTests(unittest.TestCase):
    SHARED = "成分：砂糖、明膠、果膠\n本產品生產製程廠房其設備或生產管線有處理牛奶、{}、魚類、蛋、堅果類，可能導致過敏症狀。"

    def check(self, owner, restriction, text):
        bot.set_diet(owner, restriction)
        result = {"text": "品名：測試軟糖\n" + text, "confidence": 0.9, "fields": {}}
        client = Client()
        answer = {"source": "llm", "verdict": "ok", "reasons": []}
        with patch.object(bot, "call_server", side_effect=lambda path, body: answer if path.endswith("check") else None):
            bot.on_photo(client, owner, result, {})
        return client.sent[0][1]

    def test_unreadable_allergen_is_not_reported_as_clear(self):
        self.assertIn("沒有發現衝突", self.check(50, "芝麻過敏", self.SHARED.format("大豆、花生")))
        unclear = self.check(51, "花生過敏", self.SHARED.format("笑萱令彩"))
        self.assertNotIn("沒有發現衝突", unclear)
        self.assertIn("可能沒有讀完整", unclear)

    def test_shared_factory_is_may_contain(self):
        self.assertIn("不建議：可能含有花生", self.check(52, "花生過敏", self.SHARED.format("大豆、花生")))
        self.assertIn("不建議：含有奶類", self.check(53, "牛奶過敏", "成分：砂糖、奶粉\n" + self.SHARED[12:].format("花生")))

    def test_cropped_ingredient_label(self):
        card = self.check(54, "大豆過敏", "分:水、簧豆(袋裝食品級·非基因改造)\n本產品含有過敏原:豆類成分")
        self.assertIn("成分：水、黃豆", card)
        self.assertIn("不建議：含有大豆", card)
        self.assertNotIn(":豆", card)


class DateTests(unittest.TestCase):
    def test_opened_days_must_be_printed(self):
        for text, days in (("保存期限:12個月\n開封後請儘早食用完畢", set()), ("未開封可保存13天，開封後請儘速飲用", set()),
                           ("開封後請於7日內食用完畢", {7}), ("開封後冷藏2週", {14}), ("開封後二十一日內", {21}),
                           ("Use within 30 days after opening", {30})):
            with self.subTest(text=text):
                self.assertEqual(app.opened_days(text), days)

    def test_invalid_month_is_rejected(self):
        for text in ("2026-13", "2026/00", "2026-99-01"):
            self.assertIsNone(bot.parse_date(text))
        self.assertEqual(bot.parse_date("2026-12"), "2026-12-31")
        self.assertEqual(bot.parse_date("115/2"), "2026-02-28")


class ReminderTests(unittest.TestCase):
    def setUp(self):
        bot.MENU_READY = True
        bot.execute("DELETE FROM meds")
        bot.execute("DELETE FROM sent")
        bot.set_med(20, "12:00 阿斯匹靈")
        for owner in (20, 21):
            bot.mark_sent(owner, "daily", "2026-12-16")

    def test_retry_after_network_failure_then_send_once(self):
        bot.tick(Client(URLError("offline")), {20}, datetime(2026, 12, 16, 12, 0, 5))
        online = Client()
        bot.tick(online, {20}, datetime(2026, 12, 16, 12, 0, 30))
        bot.tick(online, {20}, datetime(2026, 12, 16, 12, 1, 0))
        self.assertEqual(len(online.sent), 1)

    def test_blocked_user_is_not_retried(self):
        blocked = Client(HTTPError("", 403, "Forbidden", None, None))
        bot.tick(blocked, {20}, datetime(2026, 12, 16, 12, 0, 5))
        online = Client()
        bot.tick(online, {20}, datetime(2026, 12, 16, 12, 0, 30))
        self.assertEqual(online.sent, [])


class ConnectionTests(unittest.TestCase):
    def test_broken_server_response_falls_back(self):
        with patch.dict(os.environ, {"SHELFLIFE_SERVER": "http://127.0.0.1:1", "SHELFLIFE_API_KEY": "test"}):
            with patch.object(bot, "build_opener") as opener:
                opener.return_value.open.side_effect = IncompleteRead(b"")
                self.assertIsNone(bot.call_server("/v1/chat", {}))

    def test_one_bad_message_does_not_stop_the_bot(self):
        updates = [{"update_id": 1, "message": {}}, {"update_id": 2, "message": {}}]
        handled = []

        def handle(client, message, *args):
            handled.append(message)
            if len(handled) == 1:
                raise TypeError("bad message")

        def call(self, method, **body):
            if body["offset"] == 0:
                return updates
            self.final_offset = body["offset"]
            raise KeyboardInterrupt

        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test", "TELEGRAM_CHAT_IDS": "1", "TELEGRAM_GROUP_IDS": "",
                                     "OCR_URL": "http://127.0.0.1:1", "OCR_SHARED_KEY": "test"}), \
                patch.object(bot, "tick"), \
                patch.object(telegram_ocr, "handle", handle), \
                patch.object(telegram_ocr.Telegram, "call", call):
            with self.assertRaises(KeyboardInterrupt):
                telegram_ocr.main()
        self.assertEqual(len(handled), 2)


if __name__ == "__main__":
    unittest.main()
