"""链路层误码重传回归测试。

验证误码不再静默丢字节（会打坏 SSH / nc 明文），而是 RTO 退避后重传同一块：
1. 误码后数据完整到达，只是变慢（卡顿而不是缺字/断开）；
2. 连续误码超过 LINK_MAX_RETRIES 次才判定链路失步断开；
3. announce=False（真实主机通道）不往字节流里写提示文本；
4. RTO 随重传次数指数退避，并随轨道传播时延增长（GEO > LEO）；
5. 单块误码率随 ISL 跳数与姿态额外误码上升。

用法：python tests/link_loss_test.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config, link_proxy  # noqa: E402
from app.link_proxy import LinkProxy  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}")
    else:
        FAIL += 1
        print(f"[FAIL] {name} {extra}")


class FakeReader:
    def __init__(self, chunks: list[bytes]):
        self.chunks = list(chunks)

    async def read(self, n: int) -> bytes:
        if not self.chunks:
            return b""
        return self.chunks.pop(0)


class FakeWriter:
    def __init__(self) -> None:
        self.buf = bytearray()

    def write(self, b: bytes) -> None:
        self.buf.extend(b)

    async def drain(self) -> None:
        pass


def make_state(**kw: object) -> dict:
    base = {
        "loss_probability": 0.02,
        "route_hops": 0,
        "isl_loss_per_hop": 0.0,
        "attitude_extra_loss": 0.0,
        "attitude_bandwidth_scale": 1.0,
        "total_one_way_ms": 0.0,
        "delay_one_way_ms": 0.0,
        "visible": True,
        "route_status": "ok",
        "link_margin_db": 8.0,
    }
    base.update(kw)
    return base


async def run_pump(state: dict, seq: list[float], *, announce: bool = True,
                   rto: float = 0.02, chunks: list[bytes] | None = None) -> tuple[bytearray, float]:
    """用可控随机数序列跑一次 _pump，返回写入的字节与耗时。"""
    orig_context = LinkProxy._context
    orig_attach = LinkProxy.attach_attitude
    orig_rto = LinkProxy._rto_seconds
    orig_random = link_proxy.random.random
    it = iter(seq)

    LinkProxy._context = staticmethod(lambda st, slug: dict(st))  # type: ignore[assignment]
    LinkProxy.attach_attitude = staticmethod(lambda ctx, tid, slug: ctx)  # type: ignore[assignment]
    LinkProxy._rto_seconds = staticmethod(lambda cur, attempt: rto)  # type: ignore[assignment]
    link_proxy.random.random = lambda: next(it, 0.99)  # type: ignore[assignment]
    try:
        proxy = LinkProxy(lambda: dict(state))
        writer = FakeWriter()
        t0 = time.monotonic()
        await proxy._pump(FakeReader(chunks or [b"status\n"]), writer, "G05", 1,
                          announce=announce, bandwidth=10_000_000)
        return writer.buf, time.monotonic() - t0
    finally:
        LinkProxy._context = orig_context  # type: ignore[assignment]
        LinkProxy.attach_attitude = orig_attach  # type: ignore[assignment]
        LinkProxy._rto_seconds = orig_rto  # type: ignore[assignment]
        link_proxy.random.random = orig_random  # type: ignore[assignment]


async def main() -> int:
    # 1) 两次误码后成功：数据完整，耗时包含两次 RTO，不是丢数据
    buf, took = await run_pump(make_state(), [0.0, 0.0, 0.99], rto=0.03)
    check("误码后重传：数据完整到达（无缺字）", bytes(buf) == b"status\n", bytes(buf))
    check("误码后重传：终端表现为卡顿（含 2×RTO 延迟）", took >= 0.05, round(took, 3))

    # 2) 正常无丢包：数据原样立即写入
    buf, took = await run_pump(make_state(), [0.99])
    check("无误码：数据立即写入", bytes(buf) == b"status\n" and took < 0.05, (bytes(buf), took))

    # 3) 连续误码超过上限：判定链路失步，给出 [LINK LOST]
    buf, _ = await run_pump(make_state(), [0.0] * 20, announce=True, rto=0.005)
    check("连续误码超限：判定链路失步", b"[LINK LOST]" in buf and "链路失步" in buf.decode("utf-8", "ignore"),
          bytes(buf))
    check("连续误码超限：未把半截数据写下去", b"status" not in buf, bytes(buf))

    # 4) announce=False（真实主机 ssh 通道）：不写任何提示文本
    buf, _ = await run_pump(make_state(), [0.0] * 20, announce=False, rto=0.005)
    check("真实主机通道：断开时不污染字节流", len(buf) == 0, bytes(buf))

    # 5) RTO 退避与轨道差异
    rto_leo_1 = LinkProxy._rto_seconds({"total_one_way_ms": 4.0}, 1)
    rto_leo_2 = LinkProxy._rto_seconds({"total_one_way_ms": 4.0}, 2)
    rto_leo_3 = LinkProxy._rto_seconds({"total_one_way_ms": 4.0}, 3)
    rto_geo_1 = LinkProxy._rto_seconds({"total_one_way_ms": 120.0}, 1)
    check("RTO 指数退避（第 2 次 > 第 1 次，第 3 次 > 第 2 次）",
          0.15 < rto_leo_1 < rto_leo_2 < rto_leo_3, (rto_leo_1, rto_leo_2, rto_leo_3))
    check("RTO 含传播时延（GEO > LEO）", rto_geo_1 > 0.4 and rto_geo_1 > rto_leo_1 * 1.5,
          (rto_leo_1, rto_geo_1))

    # 6) 单块误码率：ISL 跳数、姿态额外误码都会叠加
    base = LinkProxy._block_loss(make_state(loss_probability=0.02, isl_loss_per_hop=0.01, route_hops=0))
    hop3 = LinkProxy._block_loss(make_state(loss_probability=0.02, isl_loss_per_hop=0.01, route_hops=3))
    tilt = LinkProxy._block_loss(make_state(loss_probability=0.02, attitude_extra_loss=0.3))
    check("单块误码率随 ISL 跳数上升", hop3 > base, (base, hop3))
    check("单块误码率随姿态指向额外误码上升", tilt > base + 0.2, (base, tilt))

    # 7) 三轨道误码参数已上调到可感知量级，但仍在合理范围
    floors = {k: config.ORBIT_DEFS[k]["loss_floor"] for k in ("leo", "meo", "geo")}
    check("三轨道误码基线：LEO 2% / MEO 1% / GEO 0.5%",
          floors == {"leo": 0.02, "meo": 0.01, "geo": 0.005}, floors)

    print(f"\nLINK LOSS TEST: {PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
