#!/usr/bin/env python3
"""Local reply receiver for the browser naming loop of scripts/ai_name.py.

  ai_feed.py [--root out/symbols/ai/replies] [--port 8765]

Serves on 127.0.0.1 only. The chat pages (Gemini web, Codex cloud) block fetch() to
other hosts, and the extension returns at most ~1 KB per script call, so the page
loop hands its collected answers over with one top-level form POST:

  POST /bulk     form fields: dir=<run name>, data=<JSON {"XXXXXXXX": "reply text"}>
  GET  /put      ?dir=<run name>&addr=XXXXXXXX&t=<reply text>
  GET  /putmany  ?dir=<run name>&data=<JSON as above>&back=<chat URL>
                 (keep the URL under 60 KB; answers 302 to the chat URL)

Each reply is written to <root>/<dir>/XXXXXXXX.txt. Nothing leaves the machine
through this server.
"""
import argparse
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import symbolize as S  # noqa: E402


BACK_OK = ("https://gemini.google.com/", "https://chatgpt.com/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.join(S.ROOT, "out", "symbols", "ai", "replies"))
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()

    class H(BaseHTTPRequestHandler):
        def reply(self, code, body):
            body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def save(self, d, data):
            if not re.fullmatch(r"[A-Za-z0-9_]{1,40}", d):
                return -1
            out = os.path.join(a.root, d)
            os.makedirs(out, exist_ok=True)
            n = 0
            for addr, txt in data.items():
                if re.fullmatch(r"[0-9A-Fa-f]{8}", addr) and isinstance(txt, str):
                    with open(os.path.join(out, addr.upper() + ".txt"), "w", encoding="utf-8", newline="\n") as f:
                        f.write(txt.strip() + "\n")
                    n += 1
            return n

        def do_GET(self):
            # /put?dir=<run>&addr=XXXXXXXX&t=<reply>: one reply per request (image beacon
            # or top-level navigation; the chat pages allow neither fetch nor form posts).
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/put":
                n = self.save(q.get("dir", [""])[0], {q.get("addr", [""])[0]: q.get("t", [""])[0]})
                self.reply(200 if n == 1 else 400, f"saved {n}")
            elif u.path == "/putmany":
                try:
                    n = self.save(q.get("dir", [""])[0], json.loads(q.get("data", ["{}"])[0]))
                except ValueError:
                    n = -1
                back = q.get("back", [""])[0]
                if n >= 0 and back.startswith(BACK_OK):
                    # go straight back to the chat page: a tab left on 127.0.0.1 makes the
                    # browser extension refuse every later call
                    self.send_response(302)
                    self.send_header("Location", back)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.reply(200 if n >= 0 else 400, f"saved {n}")
            else:
                self.reply(200, "ai_feed receiver")

        def do_POST(self):
            q = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
            d = q.get("dir", [""])[0]
            if self.path != "/bulk" or not re.fullmatch(r"[A-Za-z0-9_]{1,40}", d):
                self.reply(400, "bad request")
                return
            try:
                data = json.loads(q.get("data", ["{}"])[0])
            except ValueError:
                self.reply(400, "bad json")
                return
            n = self.save(d, data)
            self.reply(200, f"saved {n} replies to {d}")

        def log_message(self, *args):
            pass

    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()
