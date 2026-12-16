from http.client import HTTPException
import json
import os
import sqlite3
import sys
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

import shelflife_bot

MAX_IMAGE = 12 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024


def fetch(url, payload=None, headers=None, timeout=60, limit=MAX_JSON):
    request = Request(url, data=payload, headers=headers or {})
    with urlopen(request, timeout=timeout) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Response exceeds size limit")
    return data


def recognize(image):
    if not image or len(image) > MAX_IMAGE:
        raise ValueError("Image is empty or too large")
    headers = {"Content-Type": "application/octet-stream", "Authorization": "Bearer " + os.environ["OCR_SHARED_KEY"]}
    return json.loads(fetch(os.environ["OCR_URL"], image, headers, timeout=240))


class Telegram:
    def __init__(self, token):
        self.api = "https://api.telegram.org/bot" + token + "/"
        self.files = "https://api.telegram.org/file/bot" + token + "/"

    def call(self, method, **body):
        response = json.loads(fetch(self.api + method, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"}))
        if not response.get("ok"):
            raise ValueError("Telegram API request failed")
        return response["result"]

    def download(self, item):
        if item.get("file_size", 0) > MAX_IMAGE:
            raise ValueError("Image is too large")
        info = self.call("getFile", file_id=item["file_id"])
        return fetch(self.files + quote(info["file_path"], safe="/"), limit=MAX_IMAGE)

    def send(self, chat_id, message, **options):
        for start in range(0, len(message), 1800):
            self.call("sendMessage", chat_id=chat_id, text=message[start:start + 1800], **options)


GROUP_PROMPT = "請回覆這則訊息並附上要辨識的包裝照片。"


def image_item(message):
    photos = message.get("photo")
    document = message.get("document", {})
    return photos[-1] if photos else (
        document if document.get("mime_type", "").startswith("image/") else None
    )


def reply_options(message):
    options = {"reply_parameters": {"message_id": message["message_id"],
                                    "allow_sending_without_reply": True}}
    if message.get("is_topic_message"):
        options["message_thread_id"] = message["message_thread_id"]
    return options


def handle(client, message, allowed, groups=(), bot_name=""):
    chat = message.get("chat", {})
    chat_id = chat.get("id")
    in_group = chat.get("type") in {"group", "supergroup"} and chat_id in groups
    if not in_group and (chat.get("type") != "private" or chat_id not in allowed):
        return
    if shelflife_bot.on_message(client, message, in_group, bot_name,
                                reply_options(message) if in_group else {}):
        return
    item = image_item(message)
    options = {}
    if in_group:
        reply = message.get("reply_to_message", {})
        command = (message.get("caption") or message.get("text") or "").lower().split()[:1]
        requested = command == ["/ocr@" + bot_name] or command == ["/ocr"]
        prompted = (reply.get("from", {}).get("username", "").lower() == bot_name
                    and reply.get("text") == GROUP_PROMPT)
        if not requested and not prompted:
            return
        options = reply_options(message)
        if requested:
            item = item or image_item(reply)
            if item is None:
                client.send(chat_id, GROUP_PROMPT, **options)
                return
    if item is None:
        return
    try:
        result = recognize(client.download(item))
    except (OSError, ValueError, KeyError, HTTPException):
        client.send(chat_id, "這次無法處理圖片。請確認檔案大小小於 12 MB，或稍後再試。", **options)
        return
    shelflife_bot.on_photo(client, chat_id, result, options)
    if in_group:
        print("Telegram accepted group OCR summary", flush=True)


def main():
    allowed, groups = ({int(value) for value in os.environ.get(name, "").split(",") if value.strip()}
                       for name in ("TELEGRAM_CHAT_IDS", "TELEGRAM_GROUP_IDS"))
    missing = [name for name in ("TELEGRAM_BOT_TOKEN", "OCR_URL", "OCR_SHARED_KEY") if not os.environ.get(name)]
    if missing or not (allowed or groups):
        raise SystemExit("Missing settings: " + ", ".join(missing or ["TELEGRAM_CHAT_IDS or TELEGRAM_GROUP_IDS"]))
    client = Telegram(os.environ["TELEGRAM_BOT_TOKEN"])
    bot_name = client.call("getMe")["username"].lower() if groups else ""
    offset = 0
    while True:
        try:
            shelflife_bot.tick(client, allowed | groups)
            updates = client.call("getUpdates", timeout=20, offset=offset,
                                  allowed_updates=["message", "callback_query"])
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    if "callback_query" in update:
                        shelflife_bot.on_callback(client, update["callback_query"], allowed | groups)
                    else:
                        handle(client, update.get("message", {}), allowed, groups, bot_name)
                except Exception as exc:
                    print("Update failed ({})".format(type(exc).__name__), file=sys.stderr, flush=True)
        except (OSError, ValueError, KeyError, HTTPException, sqlite3.Error) as exc:
            print("Request failed ({}), retrying in five seconds".format(type(exc).__name__),
                  file=sys.stderr, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
