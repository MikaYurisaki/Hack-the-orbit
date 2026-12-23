#!/usr/bin/env python3
"""按官方 phasor 题目生成逻辑产出 BPSK 基带 WAV（选手附件 challenge.wav）。

官方 generator/create_bpsk.py 用 GNU Radio 的 generic_mod：
  BPSK、samples_per_symbol=4、excess_bw=0.35、无差分、32 kHz 单声道 16-bit，
  文本为 "THE FLAG IS: {FLAG}" 重复 20 次。
这里用 numpy 直接做同参数的 BPSK + 根升余弦成形，生成标准可解调的实基带
WAV，使每队拿到带自己 FLAG 的 SDR 采样。
"""
import os
import wave
from pathlib import Path

import numpy as np

FLAG_PREFIX = "THE FLAG IS: "
REPEAT = 20
SPS = 4
SAMPLE_RATE = 32000
EXCESS_BW = 0.35
SPAN = 11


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


def generate(flag: str, out_path: Path) -> None:
    text = (FLAG_PREFIX + flag) * REPEAT
    raw = np.frombuffer(text.encode("ascii"), dtype=np.uint8)
    bits = np.unpackbits(raw)
    symbols = np.where(bits == 0, 1.0 + 0j, -1.0 + 0j)
    y = pulse_shape(symbols).real
    peak = float(np.max(np.abs(y))) or 1.0
    pcm = np.clip(np.round(y / peak * 0.85 * 32767.0), -32768, 32767).astype("<i2")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    tmp.replace(out_path)


def main() -> None:
    flag = os.getenv("FLAG", "SATCTF{phasor_test}")
    out = Path(os.getenv("HAS_WAV_OUT", "challenge.wav"))
    generate(flag, out)


if __name__ == "__main__":
    main()
