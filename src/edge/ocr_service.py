import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os

import cv2
import numpy as np

from medicine_ocr import make_engine, make_english_engine, recognize
from telegram_ocr import MAX_IMAGE, MAX_JSON

ADDRESS = ("127.0.0.1", 8765)


class OCRHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(20)
        super().setup()

    def reply(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        if len(body) > MAX_JSON:
            status, body = 413, b'{"error":"OCR result exceeds size limit"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/ocr":
            self.reply(404, {"error": "Unknown endpoint"})
            return
        token = self.headers.get("Authorization", "").encode("utf-8")
        if not hmac.compare_digest(token, self.server.authorization):
            self.reply(401, {"error": "Invalid authorization"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_IMAGE:
            self.reply(413, {"error": "Image is empty or too large"})
            return
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("Incomplete request")
            image = cv2.imdecode(np.frombuffer(body, dtype=np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError("Invalid image")
            height, width = image.shape[:2]
            scale = min(1, 2000 / max(height, width))
            if scale < 1:
                image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        except (OSError, ValueError, cv2.error):
            self.reply(400, {"error": "Could not read image"})
            return
        try:
            result = recognize(self.server.engine, image, self.server.english)
        except (RuntimeError, ValueError, cv2.error):
            self.reply(500, {"error": "OCR failed"})
            return
        self.reply(200, result)


def main():
    key = os.environ.get("OCR_SHARED_KEY")
    if not key:
        raise SystemExit("Set OCR_SHARED_KEY")
    engine = make_engine()
    english = make_english_engine(engine)
    with HTTPServer(ADDRESS, OCRHandler) as server:
        server.engine = engine
        server.english = english
        server.authorization = ("Bearer " + key).encode("utf-8")
        print("OCR ready on {}:{}".format(*ADDRESS), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
