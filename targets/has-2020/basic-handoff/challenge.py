#!/usr/bin/env python3
"""Capt. Solo (basic-handoff) —— 本地靶场适配版。

官方流程（ticket-taker + lifecycle-manager）：
  1. 连上第一台服务，它回一句 “Please navigate to http://HOST:PORT/ in your
     favorite browser.”；
  2. 用浏览器打开该地址，页面 index.html 里有一个指向 flag.html 的链接；
  3. 点开链接，flag 在 flag.html 里。

官方容器用 apache2 + lifecycle-manager 为每个 ticket 单独开 web 端口。本靶场
没有 ticket-taker / lifecycle-manager，因此由本进程在单个连接里等价实现：
  - 在允许的端口段（17250-17299）里找一个空闲端口起临时 HTTP 服务；
  - 首次连接打印上面那句指引（之后的服务进程一直活到超时）；
  - 浏览器访问 / 返回官方 index.html，访问 /flag.html 返回 $FLAG。

页面文件取自官方 basic-handoff/challenge/index.html、404.html（原样复制）。
"""
import html
import http.server
import os
import random
import socket
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
PUBLIC_HOST = os.getenv("PUBLIC_HOST", "119.45.187.186")
PORT_MIN = int(os.getenv("HANDOFF_PORT_MIN", "17250"))
PORT_MAX = int(os.getenv("HANDOFF_PORT_MAX", "17299"))
TIMEOUT = int(os.getenv("HANDOFF_TIMEOUT", "180"))
FLAG = os.getenv("FLAG", "SATCTF{placeholder}")

INDEX_HTML = (STATIC / "index.html").read_text(encoding="utf-8") if (STATIC / "index.html").exists() else \
    '<html><body><p><a href="flag.html">This is the way.</a></p></body></html>'
NOT_FOUND_HTML = (STATIC / "404.html").read_text(encoding="utf-8") if (STATIC / "404.html").exists() else "404 Not Found"


class Handler(http.server.BaseHTTPRequestHandler):
    """只提供官方 index.html 与动态生成的 flag.html。"""
    server_version = "Apache/2.4"
    sys_version = ""

    def _send(self, body: bytes, ctype: str = "text/html", code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_GET(self):
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path in ("/", "/index.html"):
            self._send(INDEX_HTML.encode("utf-8"))
        elif path == "/flag.html":
            # 等价官方 `echo "$FLAG" > /var/www/html/flag.html`
            self._send((FLAG + "\n").encode("utf-8"), "text/html")
        else:
            self._send(NOT_FOUND_HTML.encode("utf-8"), "text/html", code=404)

    def log_message(self, *args):
        # 访问日志走 stderr，bridge 只转为日志，不污染给选手的 stdout
        sys.stderr.write("[basic-handoff http] " + " ".join(str(a) for a in args) + "\n")


def start_server():
    ports = list(range(PORT_MIN, PORT_MAX + 1))
    random.shuffle(ports)
    for port in ports:
        try:
            srv = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
            srv.daemon_threads = True
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            return srv, port
        except OSError:
            continue
    raise RuntimeError("no free handoff http port in range")


def main():
    srv, port = start_server()
    sys.stdout.write(f"Please navigate to http://{PUBLIC_HOST}:{port}/ in your favorite browser.\n")
    sys.stdout.write(f"You have {TIMEOUT} seconds.\n")
    sys.stdout.flush()
    try:
        time.sleep(TIMEOUT)
    finally:
        try:
            srv.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    main()
