#!/usr/bin/env python3
"""apollo_gcm（1201 Alarm）会话入口 —— 官方 challenge.py 的单连接协议包装。

官方形态：challenge.py 在 stdio 上问“PI 的浮点值是多少”，同时用 patch.sh/yaYUL
把本队 SEED 对应的坏 PI 写进 Comanche055 的 TIME_OF_FREE_FALL.agc 并重编 ROM，
再起 yaAGC 监听一个独立 TCP 端口（DSKY 协议），选手需连第二个端口从 DSKY 读出
那个常数，再回到 stdio 作答。当前 bridge 每题只暴露一个公网端口，因此本包装：

  1. 每次连接在临时目录复制一份可写的 Comanche055 源码，按官方 challenge.py
     的同一算法（badPi = random.random()+3，random.seed(now)；padSteps/填充
     由 SEED 决定）改写 TIME_OF_FREE_FALL.agc；
  2. 调用 yaYUL 重编 MAIN.agc 并替换 Comanche055.bin；
  3. 选定空闲端口起 yaAGC（二进制已改为只绑 127.0.0.1），等它就绪；
  4. 在同一条 stdio 连接上复用两种帧：
       - 4 字节 DSKY FormIoPacket（二进制）原样转发给本机 yaAGC，回包原样写回；
       - ASCII 浮点数字行作为最终答案，按官方 math.isclose(..., rel_tol=1e-6)
         判定，正确输出 "You Got it!" 与 FLAG。
  5. 退出时 kill yaAGC 并删除临时目录。
"""
from __future__ import annotations

import datetime
import math
import os
import random
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BIN_YAAGC = os.path.join(HERE, "bin", "yaAGC")
BIN_YAYUL = os.path.join(HERE, "bin", "yaYUL")
RES_SRC = os.path.join(HERE, "Resources", "source", "Comanche055")


def out(text: str) -> None:
    os.write(1, text.encode())


def prepare_workspace(seed: int):
    work = tempfile.mkdtemp(prefix="apollo_gcm_")
    src_dir = os.path.join(work, "Resources", "source", "Comanche055")
    os.makedirs(os.path.dirname(src_dir), exist_ok=True)
    shutil.copytree(RES_SRC, src_dir)
    for ini in ("LM.ini", "CM.ini"):
        shutil.copy2(os.path.join(HERE, "Resources", ini), os.path.join(work, "Resources", ini))

    # ---- 官方 challenge.py 的坏 PI 注入逻辑（逐行照搬） ----
    # Python 3.12 的 random.seed 不再接受 datetime，改用等价含义的当前时间戳
    random.seed(datetime.datetime.now().timestamp())
    bad_pi = random.random() + 3
    random.seed(seed)
    pad_steps = 1 + random.randint(0, 10)
    goal = "{:1.09f}".format(bad_pi)

    filename = os.path.join(src_dir, "TIME_OF_FREE_FALL.agc")
    with open(filename, "r") as f:
        lines = f.readlines()
    index = next(i for i, v in enumerate(lines) if "RTMUM" in v)
    with open(filename, "w") as f:
        for ii in range(0, index + 1):
            f.write(lines[ii])
        for ii in range(0, pad_steps, 1):
            f.write("RTMUM/{}\tDEC\t{:1.05f} B-4\n".format(ii, random.random()))
        f.write("PI/16\t2DEC\t{} B-4\n".format(goal))
        for ii in range(index + 2, len(lines)):
            f.write(lines[ii])

    # ---- 官方 patch.sh：yaYUL --html MAIN.agc 后复制为 Comanche055.bin ----
    r = subprocess.run([BIN_YAYUL, "--html", "MAIN.agc"], cwd=src_dir,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120)
    main_bin = os.path.join(src_dir, "MAIN.agc.bin")
    if not os.path.exists(main_bin):
        sys.stderr.write("[apollo_gcm] yaYUL failed rc=%s: %s\n" % (
            r.returncode, r.stderr.decode("utf-8", "replace")[-2000:]))
        raise RuntimeError("yaYUL failed")
    shutil.copyfile(main_bin, os.path.join(src_dir, "Comanche055.bin"))
    return work, bad_pi


def start_agc(work: str):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    proc = subprocess.Popen(
        [BIN_YAAGC,
         "--core=Resources/source/Comanche055/Comanche055.bin",
         "--cfg=Resources/LM.ini",
         "--cfg=Resources/CM.ini",
         "--port=%d" % port],
        cwd=work, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 6.0
    last = None
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("yaAGC exited rc=%s" % proc.returncode)
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=0.3)
            return proc, sock
        except OSError as e:
            last = e
            time.sleep(0.1)
    raise RuntimeError("yaAGC did not listen: %r" % (last,))


def main() -> int:
    flag = os.getenv("FLAG")
    seed = int(os.getenv("SEED", "1"))
    timeout_s = int(os.getenv("TIMEOUT", "300"))
    if not flag:
        print("Error: no FLAG environment variable provided", file=sys.stderr)
        return 1

    t0 = time.time()
    work = None
    proc = None
    agc = None
    try:
        work, bad_pi = prepare_workspace(seed)
        proc, agc = start_agc(work)
        agc.setblocking(False)

        out("""
    The rope memory in the Apollo Guidance Computer experienced an unintended 'tangle' just
prior to launch. While Buzz Aldrin was messing around with the docking radar and making Neil
nervous; he noticed the value of PI was slightly off but wasn't exactly sure by how much. It
seems that it was changed to something slightly off 3.14 although still 3 point something.
The Commanche055 software on the AGC stored the value of PI under the name "PI/16", and
although it has always been stored in a list of constants, the exact number of constants in
that memory region has changed with time.

    Help Buzz tell ground control the floating point value PI by connecting your DSKY to the
AGC Commanche055 instance. On this connection you may send DSKY FormIoPacket frames (4-byte
binary packets, channel 015 key codes) at any time; replies are written back on the same
connection. When you have read PI from the DSKY, send the floating point value of PI as a
plain text line (for example 3.141592653) followed by Enter.

What is the floating point value of PI?:
""")
        buf = b""
        agc_open = True
        while True:
            if time.time() - t0 > timeout_s:
                out("Timeout, goodbye!\n")
                return 0
            watch = [0] + ([agc] if agc_open else [])
            try:
                rlist, _, _ = select.select(watch, [], [], 0.2)
            except (InterruptedError, OSError):
                continue
            if agc in rlist:
                try:
                    data = agc.recv(65536)
                except BlockingIOError:
                    data = None
                except OSError:
                    data = b""
                if data:
                    os.write(1, data)
                elif data == b"":
                    agc_open = False
            if 0 in rlist:
                try:
                    chunk = os.read(0, 4096)
                except BlockingIOError:
                    chunk = None
                if chunk == b"":
                    if not buf and agc_open:
                        # 客户端关闭写端：结束
                        return 0
                    if not buf:
                        return 0
                    # 残留不足 4 字节也尝试按文本处理
                elif chunk:
                    buf += chunk
            if buf:
                stripped = buf.lstrip(b" \t\r\n")
                if stripped[:1] in (b"-", b"+", b".") or (stripped[:1].isdigit() if stripped[:1] else False):
                    if b"\n" in buf:
                        line = buf.split(b"\n", 1)[0].strip()
                        try:
                            guess = float(line.decode("utf-8", "replace"))
                        except ValueError:
                            out("Enter answer as float!\n")
                            return 0
                        if math.isclose(guess, bad_pi, rel_tol=0.000001):
                            out("You Got it!\n%s\n" % flag)
                        else:
                            out("Wrong!\nGoodbye!\n")
                        return 0
                elif len(buf) >= 4:
                    n = (len(buf) // 4) * 4
                    if agc_open:
                        try:
                            agc.setblocking(True)
                            agc.sendall(buf[:n])
                            agc.setblocking(False)
                        except OSError:
                            agc_open = False
                    buf = buf[n:]
    except Exception as e:
        sys.stderr.write("[apollo_gcm] error: %r\n" % (e,))
        return 1
    finally:
        try:
            if agc:
                agc.close()
        except Exception:
            pass
        try:
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        except Exception:
            pass
        if work:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
