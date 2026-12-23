#!/usr/bin/env python3
"""Sun? On My Sat? Again? (sparc2) 会话包装：按队注入 cookie/flag 后起 QEMU(LEON3/RTEMS)。

官方题目是一个 RTEMS(SPARC LEON3) 固件，经 stdin/stdout 以"每行一个 hex 串 =
一串字节"的方式喂给串口。这里等价替换官方 challenge.py（原版是 py2），并把
每个连接放到独立临时目录、写队列专属的 task.elf（cookie + flag 打补丁），
避免多队并发互相覆盖文件。
"""
import hashlib
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC_ELF = os.path.join(HERE, "challenge.elf")
MAGIC = b"\xde\xad\xbe\xef"  # 官方 generator 在 ELF 的 COOKIE[] 里替换的 4 字节
TIMEOUT = int(os.getenv("TIMEOUT", "300"))
FLAG = os.getenv("FLAG", "SATCTF{sparc2_placeholder}")
SEED = os.getenv("SEED", "DEADBEEF")


def out(data: bytes) -> None:
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except (BrokenPipeError, OSError):
        pass


def build_elf(path: str) -> None:
    data = bytearray(open(SRC_ELF, "rb").read())
    if MAGIC in data:
        cookie = hashlib.sha256(SEED.encode()).digest()[:4]
        data = bytearray(bytes(data).replace(MAGIC, cookie))
    raw = bytes(data)
    fstart = raw.find(b"FLAG{")
    if fstart >= 0:
        fend = raw.find(b"}", fstart)
        slot = fend - fstart + 1
        flag = FLAG.encode()
        if len(flag) > slot:
            flag = flag[: slot - 1] + b"}"
        data[fstart : fstart + len(flag)] = flag
        data[fstart + len(flag) : fend + 1] = b"\x00" * (slot - len(flag))
    with open(path, "wb") as f:
        f.write(data)


def spawn(workdir: str):
    elf = os.path.join(workdir, "challenge.elf")
    build_elf(elf)
    err = open(os.path.join(workdir, "qemu.log"), "wb")
    return subprocess.Popen(
        ["qemu-system-sparc", "-no-reboot", "-nographic", "-M", "leon3_generic",
         "-m", "64M", "-kernel", "./challenge.elf"],
        cwd=workdir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=err, bufsize=0,
    )


def read_line(fd: int, timeout: float) -> bytes:
    """从 qemu stdout 读一行（带超时）；EOF 返回 b''。"""
    buf = bytearray()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r, _, _ = select.select([fd], [], [], max(0.0, end - time.monotonic()))
        if not r:
            break
        b = os.read(fd, 1)
        if not b:
            return b""
        buf += b
        if b == b"\n":
            break
    return bytes(buf)


def send_hex_line(line: bytes, qin, qout_fd: int) -> None:
    s = line.decode("ascii", "replace")
    try:
        if len(s) % 2:
            raise ValueError("odd")
        msg = bytes.fromhex(s)
    except ValueError:
        if len(s) % 2:
            out(b"Odd Number of Hex Digits, skipping\r\n")
        else:
            out(b"Invalid Hex Digits, skipping\r\n")
        return
    # 固件串口读的是 ASCII 十六进制字符（readHexMsg/_readOne），
    # 与官方 challenge.py 一致：把整行 hex 规范成小写 hex 字符流再喂给 QEMU。
    for b in msg.hex().encode("ascii"):
        try:
            qin.write(bytes([b]))
            qin.flush()
        except (BrokenPipeError, OSError):
            return
        resp = bytearray()
        break_out = False
        while True:
            r, _, _ = select.select([qout_fd], [], [], 0.2)
            if not r:
                break
            got = os.read(qout_fd, 1)
            if not got:
                return
            if got == bytes([b]):
                break
            resp += got
            if b"Error" in resp:
                break_out = True
                break
        out(bytes(resp))
        if break_out:
            break
    # 固件串口按行读 hex 字符流：必须再给一个回车换行，readHexMsg 才会收尾并处理本帧
    try:
        qin.write(b"\r\n")
        qin.flush()
    except (BrokenPipeError, OSError):
        return


def main() -> None:
    workdir = tempfile.mkdtemp(prefix="sparc2-")
    proc = None
    try:
        qout_fd = None
        for _ in range(3):
            proc = spawn(workdir)
            r, _, _ = select.select([proc.stdout.fileno()], [], [], 5)
            if r:
                qout_fd = proc.stdout.fileno()
                break
            proc.kill()
            proc.wait()
        if qout_fd is None or proc is None:
            out(b"Error: firmware boot timeout\r\n")
            return

        first = read_line(qout_fd, 2.0)
        if not first:
            out(b"Error: firmware no banner\r\n")
            return
        out(first)

        deadline = time.monotonic() + TIMEOUT
        inbuf = bytearray()
        qin = proc.stdin
        while time.monotonic() < deadline:
            try:
                r, _, _ = select.select([0, qout_fd], [], [], 0.1)
            except (OSError, ValueError):
                break
            if qout_fd in r:
                chunk = os.read(qout_fd, 4096)
                if not chunk:
                    break
                out(chunk)
            if 0 in r:
                chunk = os.read(0, 4096)
                if not chunk:
                    break
                inbuf += chunk
                while b"\n" in inbuf:
                    line, _, rest = bytes(inbuf).partition(b"\n")
                    inbuf = bytearray(rest)
                    line = line.strip()
                    if not line:
                        continue
                    send_hex_line(line, qin, qout_fd)
                    if proc.poll() is not None:
                        break
            if proc.poll() is not None:
                break
        else:
            out(b"Timeout: Connection Closed\r\n")
    except (KeyboardInterrupt, SystemExit):
        pass
    except Exception as e:  # noqa: BLE001
        out(f"Error: {e}\r\n".encode())
    finally:
        if proc is not None:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    main()
