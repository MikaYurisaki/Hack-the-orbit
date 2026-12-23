#!/usr/bin/env python3
"""按官方 major_tom 题目生成逻辑产出 QPSK 基带 WAV 附件 challenge.wav。

官方 generator 先把 FLAG 编进 CCSDS 遥控包（Space Packet → TC Transfer Frame
→ CLTU，并夹在歌词中间、乱序帧），再用 GNU Radio 差分 Gray-QPSK 调制：
32 kHz 双声道 16-bit（左 I / 右 Q）、每符号 8 采样、根升余弦 β=0.35。
这里保留官方 CCSDS 打包逻辑，只用 numpy 复现同参数的 QPSK 调制。
"""
import os
import random
import sys
import wave
from pathlib import Path

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
GEN = os.path.join(HERE, "generator")
sys.path.insert(0, GEN)
sys.path.insert(0, os.path.join(GEN, "utils"))
sys.path.insert(0, os.path.join(GEN, "utils", "ccsds"))

os.chdir(GEN)
import generate as official  # noqa: E402

SPS = 8
SAMPLE_RATE = 32000
EXCESS_BW = 0.35
SPAN = 11
# 差分 Gray-QPSK：输入 dibit 0,1,2,3 -> 相位点 0(+45°),1(+135°),3(-45°),2(-135°)
POINT_FOR_INPUT = np.array([0, 1, 3, 2])


def rrc_taps(sps: int, beta: float = 0.35, span: int = 11) -> np.ndarray:
    n = span * sps
    t = (np.arange(n + 1) - n / 2.0) / sps
    h = np.zeros_like(t)
    for i, ti in enumerate(t):
        if abs(ti) < 1e-12:
            h[i] = 1 - beta + 4 * beta / np.pi
        elif abs(abs(ti) - 1 / (4 * beta)) < 1e-12:
            h[i] = (beta / np.sqrt(2)) * (
                (1 + 2 / np.pi) * np.sin(np.pi / (4 * beta))
                + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta))
            )
        else:
            h[i] = (
                np.sin(np.pi * ti * (1 - beta))
                + 4 * beta * ti * np.cos(np.pi * ti * (1 + beta))
            ) / (np.pi * ti * (1 - (4 * beta * ti) ** 2))
    return h / np.sqrt(np.sum(h ** 2))


def pulse_shape(symbols: np.ndarray) -> np.ndarray:
    h = rrc_taps(SPS, EXCESS_BW, SPAN)
    up = np.zeros(len(symbols) * SPS, dtype=np.complex128)
    up[::SPS] = symbols
    return np.convolve(np.concatenate([up, np.zeros(len(h))]), h)[: len(symbols) * SPS + len(h) - 1]


def modulate_bytes(data: bytes) -> np.ndarray:
    bits = np.unpackbits(np.frombuffer(data, dtype=np.uint8))
    if len(bits) % 2:
        bits = np.append(bits, 0)
    dibits = bits[0::2] * 2 + bits[1::2]
    prev = 0
    pts = []
    for s in dibits:
        p = int((POINT_FOR_INPUT[int(s)] + prev) % 4)
        pts.append(np.exp(1j * (np.pi / 4 + np.pi / 2 * p)))
        prev = p
    return pulse_shape(np.asarray(pts))


def generate(flag: str, out_path: Path, seed: int = 0) -> None:
    random.seed(seed)
    cltu = official.build_challenge(flag.encode("utf-8"))
    data = official.preprocess_data(cltu)
    y = modulate_bytes(data)
    scale = 0.45 * 32767.0 / (float(np.max(np.abs(y))) or 1.0)
    i_pcm = np.clip(np.round(y.real * scale), -32768, 32767).astype("<i2")
    q_pcm = np.clip(np.round(y.imag * scale), -32768, 32767).astype("<i2")
    stereo = np.empty(len(i_pcm) * 2, dtype="<i2")
    stereo[0::2] = i_pcm
    stereo[1::2] = q_pcm
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(stereo.tobytes())
    tmp.replace(out_path)


def main() -> None:
    flag = os.getenv("FLAG", "SATCTF{major_tom_test}")
    seed = int(os.getenv("SEED", "0") or 0)
    out = Path(os.getenv("HAS_WAV_OUT", str(Path(HERE) / "challenge.wav")))
    generate(flag, out, seed)


if __name__ == "__main__":
    main()
