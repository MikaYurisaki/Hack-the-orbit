#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reference client for the unmodified HaaS 2022 'Black Hole' challenge.

The challenge source lives in ./challenge and is byte-identical to upstream
cromulencellc/hackasat-qualifier-2022 @ 80f9c4b5019edb2c375f72c835ffa42da1ba1252.
This client follows the upstream solver algorithm in solver/solve.py, using
only the standard library (the bridge expects the TEAM line first).
"""
import argparse
import binascii
import re
import socket


class Conn:
    def __init__(self, host, port, token):
        self.sock = socket.create_connection((host, port), timeout=20)
        self.sock.settimeout(30)
        self.buf = b""
        self.sock.sendall(("TEAM %s\n" % token).encode())

    def _fill(self):
        data = self.sock.recv(65536)
        if not data:
            raise EOFError("connection closed")
        self.buf += data

    def read_until(self, marker):
        while marker not in self.buf:
            self._fill()
        pos = self.buf.index(marker) + len(marker)
        out, self.buf = self.buf[:pos], self.buf[pos:]
        return out

    def read_line(self):
        while b"\n" not in self.buf:
            self._fill()
        line, self.buf = self.buf.split(b"\n", 1)
        return line

    def send_line(self, data):
        self.sock.sendall(data + b"\n")

    def read_all(self):
        chunks = [self.buf]
        self.buf = b""
        while True:
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks)


def solve(conn):
    conn.read_until(b"Encoded msg is: ")
    encoded_msg = binascii.unhexlify(conn.read_line().strip())
    encoded_list = list(encoded_msg)

    msg_size = 0
    guess_ones = None
    for size in range(1, 256):
        conn.read_until(b"Msg: ")
        conn.send_line(b"FF" * size)
        guess_ones = list(binascii.unhexlify(conn.read_line().strip()))
        count = sum(1 for a, b in zip(guess_ones, encoded_list) if (a ^ b) == 0)
        if count >= (256 - size):
            msg_size = size
            break
    if not msg_size:
        raise RuntimeError("could not determine the encoded message size")

    conn.read_until(b"Msg: ")
    conn.send_line("".join("%02x" % i for i in range(1, msg_size + 1)).encode())
    probe = list(binascii.unhexlify(conn.read_line().strip()))
    guess = [a ^ b ^ 0xFF for a, b in zip(probe, guess_ones)]
    transpose = [guess.index(i) for i in range(1, msg_size + 1)]
    clear = [0xFF] * msg_size
    for i in range(msg_size):
        clear[i] ^= encoded_list[transpose[i]]
        clear[i] ^= guess_ones[transpose[i]]
    answer = binascii.hexlify(bytes(clear))

    conn.read_until(b"Msg: ")
    conn.send_line(answer)
    text = conn.read_all().decode("utf-8", "replace")
    match = re.search(r"SATCTF\{[^}]+\}", text)
    if not match:
        raise RuntimeError("flag not found in response: %s" % text[-300:])
    return match.group(0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--token", required=True)
    args = ap.parse_args()
    print(solve(Conn(args.host, args.port, args.token)))


if __name__ == "__main__":
    main()
