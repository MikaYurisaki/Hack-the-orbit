#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reference client for the unmodified HaaS 2022 'Fun in the Sun' challenge.

Challenge source/assets live under ./challenge and ./static and are byte-identical
to upstream cromulencellc/hackasat-qualifier-2022 @ 80f9c4b5019edb2c375f72c835ffa42da1ba1252.
The calculation mirrors upstream solver/solver.py; it uses the isolated
skyfield 1.49 runtime in ../runtime/skyfield149 (upstream requirements.txt
just says skyfield).
"""
import argparse
import os
import re
import socket
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
RUNTIME = BASE.parent / "runtime" / "skyfield149"
sys.path.insert(0, str(RUNTIME))
os.chdir(BASE / "static")

import numpy as np
from numpy import cross, dot
from numpy.linalg import norm
from skyfield.api import load


def quaternion(u, v):
    u = np.asarray(u, dtype=float) / norm(u)
    v = np.asarray(v, dtype=float) / norm(v)
    q = np.zeros(4, dtype=float)
    q[0:3] = cross(u, v)
    q[3] = 1 + dot(u, v)
    return q / norm(q)


def compute_quaternion():
    ts = load.timescale()
    eph = load("de440s.bsp")
    sun, earth = eph["Sun"], eph["Earth"]
    t = ts.utc(2022, 5, 21, 14, 0)
    body_v = np.array([-1.0, 0.0, 0.0])
    sun_v = earth.at(t).observe(sun).position.km
    sun_v = sun_v / norm(sun_v)
    return quaternion(body_v, sun_v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--token", required=True)
    args = ap.parse_args()

    q = compute_quaternion()
    sock = socket.create_connection((args.host, args.port), timeout=20)
    sock.settimeout(30)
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

    read_until(b"Qx = ")
    sock.sendall("".join("%f\n" % x for x in q).encode())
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
