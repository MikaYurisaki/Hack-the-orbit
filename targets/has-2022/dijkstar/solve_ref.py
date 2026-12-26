#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reference client for the unmodified HaaS 2022 'Once Unop a Dijkstar' challenge.

Challenge source lives in ./challenge and is byte-identical to upstream
cromulencellc/hackasat-qualifier-2022 @ 80f9c4b5019edb2c375f72c835ffa42da1ba1252.
Route extraction mirrors upstream solver/solver.py. The official challenge is
executed in a read-only /challenge bind mount so its upstream test.sh absolute
paths keep working without editing any official file.
"""
import argparse
import re
import socket
import subprocess
from pathlib import Path

BASE = Path(__file__).resolve().parent
CHALLENGE = BASE / "challenge"


def official_route():
    out = subprocess.check_output(
        [
            "docker", "run", "--rm",
            "-v", str(CHALLENGE) + ":/challenge:ro",
            "-w", "/challenge",
            "python:3.12-slim", "bash", "/challenge/test.sh",
        ],
        stderr=subprocess.STDOUT,
        timeout=60,
    ).decode("utf-8", "replace")
    sats = out.split("\n")[1:-2]
    result = []
    for sat in sats:
        if "Starlunk-" in sat:
            result.append(sat.split("Starlunk-")[1][:-1])
    if not result:
        raise RuntimeError("route not found in upstream binary output: %s" % out[:500])
    return ", ".join(result)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--token", required=True)
    args = ap.parse_args()

    answer = official_route()
    sock = socket.create_connection((args.host, args.port), timeout=20)
    sock.settimeout(40)
    sock.sendall(("TEAM %s\n" % args.token).encode())
    buf = b""

    def fill():
        nonlocal buf
        data = sock.recv(65536)
        if not data:
            raise EOFError("connection closed")
        buf += data

    def read_until(marker):
        nonlocal buf
        while marker not in buf:
            fill()
        pos = buf.index(marker) + len(marker)
        out, buf = buf[:pos], buf[pos:]
        return out

    read_until(b"Your answer:")
    sock.sendall((answer + "\n").encode())
    chunks = [buf]
    buf = b""
    while True:
        try:
            data = sock.recv(65536)
        except socket.timeout:
            break
        if not data:
            break
        chunks.append(data)
    text = b"".join(chunks).decode("utf-8", "replace")
    match = re.search(r"SATCTF\{[^}]+\}", text)
    if not match:
        raise RuntimeError("flag not found in response: %s" % text[-300:])
    print(match.group(0))


if __name__ == "__main__":
    main()
