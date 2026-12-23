#!/usr/bin/env python3
"""按官方 phasor2 题目生成逻辑产出差分 Gray-QPSK 基带 WAV（选手附件 challenge.wav）。

官方 generator/create_qpsk.py 用 GNU Radio generic_mod：
  QPSK（Gray 映射）、differential=True、pre_diff_code=True、
  samples_per_symbol=4、excess_bw=0.35、44.1 kHz 双声道 16-bit（I/Q 分声道），
  FLAG 连续重复 16 次。
这里用 numpy 做同参数的差分 Gray-QPSK + 根升余弦成形，生成标准可解调的
复基带 WAV，使每队拿到带自己 FLAG 的 SDR 采样。
"""
import os
import wave
from pathlib import Path

import numpy as np

REPEAT = 16
SPS = 4
SAMPLE_RATE = 44100
EXCESS_BW = 0.35
SPAN = 11

# 与官方 constellation_rect / pre_diff_code 的一致映射：
# 输入 dibit 0,1,2,3 -> 相位点 0(+45°),1(+135°),3(-45°),2(-135°)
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


def generate(flag: str, out_path: Path) -> None:
    text = flag * REPEAT
    raw = np.frombuffer(text.encode("ascii"), dtype=np.uint8)
    bits = np.unpackbits(raw)
    bits = bits[: (len(bits) // 2) * 2]
    dibits = bits[0::2] * 2 + bits[1::2]
    prev = 0
    pts = []
    for s in dibits:
        p = int((POINT_FOR_INPUT[int(s)] + prev) % 4)
        pts.append(np.exp(1j * (np.pi / 4 + np.pi / 2 * p)))
        prev = p
    y = pulse_shape(np.asarray(pts))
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
    flag = os.getenv("FLAG", "SATCTF{phasor2_test}")
    out = Path(os.getenv("HAS_WAV_OUT", "challenge.wav"))
    generate(flag, out)


if __name__ == "__main__":
    main()
