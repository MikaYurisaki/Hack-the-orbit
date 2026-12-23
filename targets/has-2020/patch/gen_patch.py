#!/usr/bin/env python3
"""Bytes Away! (patch) 按队生成并缓存 cFS 运行包。

官方 generator 对每个队伍做两件事：
  1. 用 SEED 生成 paddingBuff 的随机栈帧大小（random.seed(int(SEED)); 8*randint(1,4096)）
  2. 重新编译 kit_to.so（漏洞点在 pktmgr.c 的 PKTMGR_OutputTelemetry）
本模块在 cFS 构建树（服务器上现编）里做等价的事，并额外给每队分配独立的
内部 UDP 端口（kit_ci 命令口 / kit_to 遥测口），使多队同时在线互不串扰。
产物缓存在 data/has_attach/patch/<key>/，内含：
  manifest.json / core-cpu1 / cf/ / cfs-wrapper / kit_to.so
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
CFS_DIR = Path(os.environ.get("RANGE_PATCH_CFS", "/home/ubuntu/haswork/patch/cfs"))
CACHE_DIR = Path(os.environ.get("RANGE_PATCH_CACHE", str(REPO / "data" / "has_attach" / "patch")))
MAX_SLOTS = 200
CMD_PORT_BASE = 23000
TLM_PORT_BASE = 24000


class PatchBuildError(RuntimeError):
    pass


def _key(seed: str) -> str:
    return hashlib.sha256(f"patch-bundle:{seed}".encode()).hexdigest()[:16]


def _slots_path() -> Path:
    return CACHE_DIR / "slots.json"


def _alloc_slot(key: str, seed: str) -> int:
    """按 key 持久分配 0..MAX_SLOTS-1 内的端口槽（同一队重开稳定）。"""
    p = _slots_path()
    data = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    for k, v in data.items():
        if k == key:
            return int(v["slot"])
    used = {int(v["slot"]) for v in data.values()}
    free = next((i for i in range(MAX_SLOTS) if i not in used), None)
    if free is None:
        raise PatchBuildError("patch 端口槽已用尽")
    data[key] = {"slot": free, "seed": str(seed)}
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return free


def _sub_file(path: Path, pattern: str, repl: str, expect: int = 1) -> None:
    txt = path.read_text(encoding="utf-8", errors="replace")
    new, n = re.subn(pattern, repl, txt)
    if n != expect:
        raise PatchBuildError(f"{path.name}: 期望替换 {expect} 处，实际 {n} 处（{pattern}）")
    path.write_text(new, encoding="utf-8")


def _build(seed: str, slot: int) -> dict:
    """在 cFS 源码树里写入本队参数并增量编译，返回 manifest 草稿。"""
    rng = random.Random(int(seed))
    bytes_n = 8 * rng.randint(1, 4096)
    cmd_port = CMD_PORT_BASE + slot
    tlm_port = TLM_PORT_BASE + slot
    cfs = CFS_DIR
    if not (cfs / "Makefile").exists():
        raise PatchBuildError(f"找不到 cFS 构建树: {cfs}")
    pktmgr = cfs / "apps/kit_to/fsw/src/pktmgr.c"
    to_cfg = cfs / "apps/kit_to/fsw/platform_inc/kit_to_platform_cfg.h"
    ci_cfg = cfs / "apps/kit_ci/fsw/platform_inc/kit_ci_platform_cfg.h"
    _sub_file(pktmgr, r"paddingBuff\[[A-Za-z0-9_]+\]", f"paddingBuff[{bytes_n}]")
    _sub_file(to_cfg, r"(#define\s+KIT_TO_TLM_PORT\s+)\d+", rf"\g<1>{tlm_port}")
    _sub_file(ci_cfg, r"(#define\s+KIT_CI_PORT\s+)\d+", rf"\g<1>{cmd_port}")
    r = subprocess.run(["make", "install"], cwd=str(cfs), capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        tail = (r.stdout + "\n" + r.stderr)[-1500:]
        raise PatchBuildError("make install 失败: " + tail)
    cpu1 = cfs / "build/exe/cpu1"
    return {
        "seed": str(seed), "bytes": bytes_n, "slot": slot,
        "cmd_port": cmd_port, "tlm_port": tlm_port,
        "core": str(cpu1 / "core-cpu1"),
        "cf": str(cpu1 / "cf"),
        "wrapper": str(cfs / "cfs-wrapper"),
        "kit_to": str(cpu1 / "cf/kit_to.so"),
    }


def ensure_bundle(seed: str) -> dict:
    """返回该队（按 SEED）的 cFS 运行包信息；首次会构建并缓存。"""
    key = _key(seed)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    bundle = CACHE_DIR / key
    lockf = open(CACHE_DIR / ".lock", "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        mpath = bundle / "manifest.json"
        if mpath.exists():
            try:
                m = json.loads(mpath.read_text(encoding="utf-8"))
                if (bundle / "core-cpu1").exists() and (bundle / "cf").is_dir() and (bundle / "cfs-wrapper").exists():
                    m["bundle"] = str(bundle)
                    return m
            except Exception:
                pass
        slot = _alloc_slot(key, seed)
        info = _build(seed, slot)
        tmp = CACHE_DIR / f"{key}.tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        shutil.copy2(info["core"], tmp / "core-cpu1")
        shutil.copytree(info["cf"], tmp / "cf")
        shutil.copy2(info["wrapper"], tmp / "cfs-wrapper")
        shutil.copy2(info["kit_to"], tmp / "kit_to.so")
        manifest = {
            "key": key, "seed": str(seed), "bytes": info["bytes"], "slot": slot,
            "cmd_port": info["cmd_port"], "tlm_port": info["tlm_port"],
            "kit_to_sha256": hashlib.sha256((tmp / "kit_to.so").read_bytes()).hexdigest(),
        }
        (tmp / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        if bundle.exists():
            shutil.rmtree(bundle)
        tmp.rename(bundle)
        manifest["bundle"] = str(bundle)
        return manifest
    finally:
        try:
            fcntl.flock(lockf, fcntl.LOCK_UN)
        finally:
            lockf.close()


def kit_to_path(seed: str) -> Path:
    m = ensure_bundle(seed)
    return Path(m["bundle"]) / "kit_to.so"


NOTES = """地面站 COSMOS 接口说明（Bytes Away!）
==========================================
上行（命令）：通过本服务给出的 tcp:host:port 连接后，直接发送原始 CCSDS 命令包
（8 字节命令头：StreamId(2) Sequence(2) Length(2) FunctionCode(1) Checksum(1) + 载荷）。

可用命令：
  * 流号 0x1880（KIT_TO）：
      - ENABLE_TELEMETRY 功能码 7：载荷为 128 字节目的 IP 字符串（例如 "127.0.0.1"），
        开启下行遥测输出。
  * 流号 0x1888（MM，内存管理）：
      - PEEK 功能码 2、POKE 功能码 3、DUMP_IN_EVENT 功能码 6 等。
        符号寻址结构 = Offset(uint32 小端) + SymName(64 字节，NUL 填充)。

下行（遥测）：开启后 KIT_TO 会把已订阅遥测包（含 flag 遥测包，流号 0x0886）
按 UDP 数据报格式持续回传；数据报在 TCP 流中首尾相接，无额外帧头。
  加密方式：AES-256-CBC（PKCS#7 填充）。
  密钥（ASCII）：01234567890123456789012345678901
  每个数据报 = 16 字节随机 IV + 密文。
"""


def patch_zip(seed: str) -> Path:
    """附件：本队 kit_to.so + 地面站接口说明。"""
    import zipfile
    kt = kit_to_path(seed)
    out = kt.parent / "patch.zip"
    if out.exists():
        return out
    tmp = out.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(kt, "kit_to.so")
        zf.writestr("NOTES.txt", NOTES)
    tmp.replace(out)
    return out


if __name__ == "__main__":
    import sys
    sd = sys.argv[1] if len(sys.argv) > 1 else "1234567890123"
    m = ensure_bundle(sd)
    print(json.dumps(m, ensure_ascii=False))
