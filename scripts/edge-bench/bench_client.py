import os
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

src, out = Path(sys.argv[1]), Path(sys.argv[2])
url, key = os.environ["OCR_URL"], os.environ["OCR_SHARED_KEY"]
with open(str(out / "wall_ms.txt"), "a") as wall:
    for f in sorted(src.glob("*.jpg")):
        start = time.time()
        try:
            req = Request(url, data=f.read_bytes(), headers={"Content-Type": "application/octet-stream",
                                                             "Authorization": "Bearer " + key})
            body = urlopen(req, timeout=240).read()
            (out / (f.name + ".json")).write_bytes(body)
            ok = "ok"
        except Exception as exc:
            ok = "failed " + type(exc).__name__
        ms = int((time.time() - start) * 1000)
        line = "{} {}".format(f.name, ms) if ok == "ok" else "{} {} {}".format(f.name, ok, ms)
        print(line, flush=True)
        wall.write(line + "\n")
        wall.flush()
