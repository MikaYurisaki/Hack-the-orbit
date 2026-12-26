"""Hack-a-Sat 2020 真题靶场：发题 / 附件 / 判分。

官方题容器是 stdin/stdout 服务，缺 ticket-taker（官方不开源）来做
"按队发题 + 动态 flag + 判分"。本模块补上这一层：
  - 每个队伍、每道题首次开题分配稳定 SEED → 题目由官方源码按 SEED 生成
  - FLAG 由 (slug, SEED) 经服务端密钥派生，只有服务端和题容器知道
  - nc 连接由 targets/has-2020/antenna/has_bridge.py 按端口路由到各题官方 challenge
  - 选手把 flag 拿到题目页提交，服务端恒定判分

状态以 TEAM token 为 key 持久化到 data/has_seed_map.json（bridge 同读）：
  - 服务重启后恢复已发题目，选手做到一半不会换 flag
  - seed 由 (team_id, slug) 派生，同一队重开题仍是同一道题
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path

from fastapi import Response
from fastapi.responses import FileResponse

from . import config

SEED_MAP_PATH = config.DATA_DIR / "has_seed_map.json"
HAS_DIR = config.ROOT / "targets" / "has-2020"
HAS2022_DIR = config.ROOT / "targets" / "has-2022"
ATTACH_DIR = HAS_DIR / "antenna" / "static"
ATTACH_CACHE = config.DATA_DIR / "has_attach"

# 已部署到本靶场的题（slug -> 形态）。port 要与 has_bridge.py 的路由一致。
DEPLOYED: dict[str, dict] = {
    "antenna": {
        "kind": "nc", "port": 17200,
        "attach_name": "examples.tar.gz",
        "attach_label": "examples.tar.gz（TLE + 历史样例）",
    },
    "attitude": {
        "kind": "nc", "port": 17202,
        "attach_name": "test.txt",
        "attach_label": "test.txt（星表）",
    },
    "basic-service": {
        "kind": "nc", "port": 17203,
        "attach_name": "",
        "attach_label": "",
    },
    "basic-file": {
        "kind": "file", "port": None,
        "attach_name": "flag.tar.gz",
        "attach_label": "flag.tar.gz",
    },
    "basic-handoff": {
        "kind": "nc", "port": 17204,
        "attach_name": "",
        "attach_label": "",
    },
    "verizon": {
        "kind": "nc", "port": 17205,
        "attach_name": "telemetry.xtce",
        "attach_label": "telemetry.xtce（XTCE 遥测定义）",
    },
    "spacebook": {
        "kind": "nc", "port": 17206,
        "attach_name": "test.txt",
        "attach_label": "test.txt（星表）",
    },
    "centroids": {
        "kind": "nc", "port": 17207,
        "attach_name": "",
        "attach_label": "",
    },
    "jackson": {
        "kind": "nc", "port": 17208,
        "attach_name": "stations.txt",
        "attach_label": "stations.txt（卫星 TLE 列表）",
    },
    "goose": {
        "kind": "nc", "port": 17209,
        "attach_name": "LaunchDotCom_Carnac_2.pdf",
        "attach_label": "LaunchDotCom_Carnac_2.pdf（卫星设计文档）",
    },
    "mission": {
        "kind": "nc", "port": 17210,
        "attach_name": "",
        "attach_label": "",
    },
    "bus": {
        "kind": "nc", "port": 17211,
        "attach_name": "",
        "attach_label": "",
    },
    "tweet": {
        "kind": "nc", "port": 17212,
        "attach_name": "images.tar",
        "attach_label": "images.tar（卫星拍摄图集）",
    },
    "phasor": {
        "kind": "file", "port": None,
        "attach_name": "challenge.wav",
        "attach_label": "challenge.wav（BPSK 基带采样）",
    },
    "phasor2": {
        "kind": "file", "port": None,
        "attach_name": "challenge.wav",
        "attach_label": "challenge.wav（差分 QPSK 基带采样）",
    },
    "myspace": {
        "kind": "nc", "port": 17213,
        "attach_name": "test.txt",
        "attach_label": "test.txt（星表）",
    },
    "filter": {
        "kind": "nc", "port": 17214,
        "attach_name": "",
        "attach_label": "",
    },
    "beckley": {
        "kind": "nc", "port": 17215,
        "attach_name": "",
        "attach_label": "",
    },
    "modem": {
        "kind": "nc", "port": 17216,
        "attach_name": "notes.tar.gz",
        "attach_label": "notes.tar.gz（通话解调文本 + 便签）",
    },
    "major_tom": {
        "kind": "file", "port": None,
        "attach_name": "challenge.wav",
        "attach_label": "challenge.wav（差分 Gray-QPSK 基带采样）",
    },
    "leaky": {
        "kind": "file", "port": None,
        "attach_name": "leaky.zip",
        "attach_label": "leaky.zip（Readme.txt + test.txt 计时数据）",
    },
    "rfmagic": {
        "kind": "nc", "port": 17217,
        "attach_name": "rfmagic.zip",
        "attach_label": "rfmagic.zip（firmware.bin + vmips 模拟器 + 说明）",
    },
    "chagford": {
        "kind": "nc", "port": 17218,
        "attach_name": "capture.pcap",
        "attach_label": "capture.pcap（一次正常的加密命令会话抓包）",
    },
    "rogue": {
        "kind": "nc", "port": 17219,
        "attach_name": "rogue.zip",
        "attach_label": "rogue.zip（ref.wav + sat_1..8.wav + info.txt，约 90MB）",
    },
    "sparc1": {
        "kind": "nc", "port": 17220,
        "attach_name": "test.elf",
        "attach_label": "test.elf（已打入本队 cookie 的 SPARC/RTEMS 星载固件）",
    },
    "sparc2": {
        "kind": "nc", "port": 17221,
        "attach_name": "test.elf",
        "attach_label": "test.elf（SPARC/RTEMS 星载固件，带符号与调试信息）",
    },
    "patch": {
        "kind": "nc", "port": 17222,
        "attach_name": "patch.zip",
        "attach_label": "patch.zip（本队 kit_to.so + 地面站接口说明）",
    },
    "rbs_m2": {
        "kind": "nc", "port": 17233,
        "attach_name": "rbs_m2_signals.zip",
        "attach_label": "rbs_m2_signals.zip（本队三路天线 PWM 侧信道采样 signal_0..2.bin）",
    },
    "apollo_gcm": {
        "kind": "nc", "port": 17234,
        "attach_name": "",
        "attach_label": "",
    },
    "monroe": {
        "kind": "nc", "port": 17235,
        "attach_name": "cosmos.tar.gz",
        "attach_label": "cosmos.tar.gz（COSMOS 地面站工具，约 24MB）",
    },
    "nena": {
        "kind": "file", "port": None,
        "attach_name": "challenge.wav",
        "attach_label": "challenge.wav（被噪声与频偏干扰的 DQPSK 遥测采样）",
    },
    # HaaS 3 2022 资格赛官方公开题（cromulencellc/hackasat-qualifier-2022）
    # 均为 stdin/stdout，原样从环境变量 FLAG 输出本队 flag。
    "black_hole": {
        "kind": "nc", "port": 17236,
        "attach_name": "", "attach_label": "",
    },
    "sunfun": {
        "kind": "nc", "port": 17237,
        "attach_name": "", "attach_label": "",
    },
    "dijkstar": {
        "kind": "nc", "port": 17238,
        "attach_name": "", "attach_label": "",
    },
}

_LOCK = threading.Lock()
# token -> { slug -> {seed, flag, team_id, solved} }
_STATE: dict[str, dict[str, dict]] = {}


def _flag_for(slug: str, seed: str) -> str:
    digest = hmac.new(config.FLAG_SECRET.encode(), f"has2020-{slug}:{seed}".encode(), hashlib.sha256).hexdigest()
    return f"SATCTF{{{digest[:20]}}}"


def _seed_for(team_id: int, slug: str) -> str:
    digest = hashlib.sha256(f"has2020-{slug}-seed:{team_id}:{config.FLAG_SECRET}".encode()).hexdigest()
    # basic-service 的 C 代码用 strtoul 解析 SEED（unsigned long，64 位），
    # 取 60 位（≤ 2^60）保证所有题都装得下，同时仍足够随机。
    return str(int(digest[:15], 16))


def _persist() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        payload = {
            token: {
                slug: {
                    "seed": st["seed"],
                    "flag": st["flag"],
                    "team_id": st.get("team_id"),
                    "solved": bool(st.get("solved")),
                }
                for slug, st in per.items()
            }
            for token, per in _STATE.items()
        }
    tmp = SEED_MAP_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(SEED_MAP_PATH)


def load() -> None:
    """服务启动时恢复已发题目。兼容旧的单题（antenna）格式。"""
    if not SEED_MAP_PATH.exists():
        return
    try:
        data = json.loads(SEED_MAP_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    with _LOCK:
        for token, entry in data.items():
            if not isinstance(entry, dict):
                continue
            if "seed" in entry and "flag" in entry:
                per = {"antenna": entry}   # 旧格式：顶层就是 antenna 的 seed/flag
            else:
                per = {k: v for k, v in entry.items() if isinstance(v, dict) and "seed" in v and "flag" in v}
            if not per:
                continue
            _STATE[token] = {
                slug: {
                    "seed": str(v["seed"]),
                    "flag": str(v["flag"]),
                    "team_id": v.get("team_id"),
                    "solved": bool(v.get("solved")),
                }
                for slug, v in per.items()
            }


def _get(team_id: int, token: str, slug: str) -> dict | None:
    st = _STATE.get(token, {}).get(slug)
    if st is None:
        for per in _STATE.values():
            cand = per.get(slug)
            if cand and cand.get("team_id") == team_id:
                return cand
    return st


def issue(team_id: int, token: str, slug: str = "antenna") -> dict:
    """开题：分配（或复用）该队该题的 SEED/FLAG，返回连接信息。"""
    meta = DEPLOYED.get(slug)
    if meta is None:
        return {"deployed": False, "slug": slug}
    with _LOCK:
        per = _STATE.setdefault(token, {})
        st = _get(team_id, token, slug)
        if st is None:
            seed = _seed_for(team_id, slug)
            st = {"seed": seed, "flag": _flag_for(slug, seed), "team_id": team_id, "solved": False}
            per[slug] = st
        else:
            if token not in _STATE:
                _STATE[token] = {}
            _STATE[token].setdefault(slug, st)
        st["team_id"] = team_id
        seed, flag, solved = st["seed"], st["flag"], bool(st.get("solved"))
    _persist()
    host = config.SERVER_PUBLIC_HOST
    out = {
        "slug": slug,
        "deployed": True,
        "kind": meta["kind"],
        "attach_name": meta["attach_name"] or "",
        "attach_label": meta["attach_label"] or "",
        "solved": solved,
    }
    if meta["kind"] == "nc":
        # 每题独立监听端口（17200 天线，17202/17203/… 依次往下），
        # 首行只需 TEAM <token>；端口不能互相串用。
        port = int(meta["port"])
        out.update({
            "seed": seed,
            "port": port,
            "connect_command": f"nc {host} {port}",
            "first_line": f"TEAM {token}",
        })
    if meta["attach_name"]:
        from urllib.parse import quote
        out["attachment"] = f"/api/has/attachment?token={quote(token)}&slug={quote(slug)}"
    return out


def status(team_id: int, token: str = "", slug: str = "antenna") -> dict:
    with _LOCK:
        st = _get(team_id, token, slug) if token else None
    if not st:
        return {"opened": False, "solved": False}
    return {"opened": True, "solved": bool(st.get("solved")), "seed": st["seed"]}


def submit(team_id: int, token: str, flag: str, slug: str = "antenna") -> dict:
    """判定 flag。正确则标记 solved（幂等）。"""
    with _LOCK:
        st = _get(team_id, token, slug)
        if not st:
            return {"ok": False, "error": "not_opened"}
        correct = hmac.compare_digest(str(flag).strip(), st["flag"])
        if correct:
            st["solved"] = True
        solved = bool(st["solved"])
    if correct:
        _persist()
    return {"ok": correct, "solved": solved}


def attachment_path() -> Path | None:
    p = ATTACH_DIR / "examples.tar.gz"
    return p if p.exists() else None


def _attitude_catalog(seed: str) -> Path:
    """按官方 generator 的逻辑，用同一 SEED 生成星表 test.txt（附件）。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    out = ATTACH_CACHE / f"attitude_{seed}.txt"
    if out.exists():
        return out
    gen = HAS_DIR / "attitude" / "gen_catalog.py"
    env = dict(os.environ, SEED=seed, HAS_CATALOG_OUT=str(out))
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=60)
    return out


def _myspace_catalog(seed: str) -> Path:
    """按官方 generator 同一逻辑，用同一 SEED 生成 myspace 星表 test.txt。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    out = ATTACH_CACHE / f"myspace_{seed}.txt"
    if out.exists():
        return out
    gen = HAS_DIR / "myspace" / "gen_catalog.py"
    env = dict(os.environ, SEED=seed, HAS_CATALOG_OUT=str(out))
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=120)
    return out


def _spacebook_catalog(seed: str) -> Path:
    """按官方 generator 同一逻辑，用同一 SEED 生成 spacebook 星表 test.txt。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    out = ATTACH_CACHE / f"spacebook_{seed}.txt"
    if out.exists():
        return out
    gen = HAS_DIR / "spacebook" / "gen_catalog.py"
    env = dict(os.environ, SEED=seed, HAS_CATALOG_OUT=str(out))
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=120)
    return out


def _major_tom_wav(seed: str, flag: str) -> Path:
    """按官方 major_tom 生成逻辑产出带本队 flag 的 QPSK 基带 WAV。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{seed}:{flag}".encode()).hexdigest()[:16]
    out = ATTACH_CACHE / f"major_tom_{key}_challenge.wav"
    if out.exists():
        return out
    gen = HAS_DIR / "major_tom" / "gen_wav.py"
    env = dict(os.environ, SEED=seed, FLAG=flag, HAS_WAV_OUT=str(out))
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=120)
    return out


def _modem_notes(seed: str, flag: str) -> Path:
    """按官方 modem 生成逻辑产出文字版附件（便签 + 录音解调文本）。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{seed}".encode()).hexdigest()[:16]
    out = ATTACH_CACHE / f"modem_{key}_notes.tar.gz"
    if out.exists():
        return out
    gen = HAS_DIR / "modem" / "gen_notes.py"
    env = dict(os.environ, SEED=seed, FLAG=flag, HAS_NOTES_OUT=str(out))
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=60)
    return out


def _rfmagic_zip() -> Path:
    """LaunchLink 附件：固件 + 定制 vmips 模拟器 + 说明（与队伍无关，只打一次包）。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    out = ATTACH_CACHE / "rfmagic_player.zip"
    if out.exists():
        return out
    import zipfile
    d = HAS_DIR / "rfmagic"
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(d / "firmware.bin", "firmware.bin")
        zf.write(d / "vmips", "vmips")
        zf.write(d / "README_player.txt", "README_player.txt")
    tmp.replace(out)
    return out


def _leaky_zip(seed: str, flag: str) -> Path:
    """按官方 leaky 生成逻辑产出 zip（Readme.txt + test.txt 计时数据）。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{seed}:{flag}".encode()).hexdigest()[:16]
    out = ATTACH_CACHE / f"leaky_{key}.zip"
    if out.exists():
        return out
    gen = HAS_DIR / "leaky" / "gen_leaky.py"
    env = dict(os.environ, SEED=seed, FLAG=flag, HAS_LEAKY_OUT=str(out))
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=120)
    return out


def _chagford_pcap(seed: str) -> Path:
    """按官方 generator 同一逻辑，用本队 SEED 生成一次正常会话的 capture.pcap。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    out = ATTACH_CACHE / f"chagford_{seed}_capture.pcap"
    if out.exists():
        return out
    tmp = ATTACH_CACHE / f"chagford_{seed}_{os.getpid()}.pcap.tmp"
    gen = HAS_DIR / "chagford" / "gen_capture.py"
    env = dict(os.environ, HAS_CHAGFORD_SEED=str(seed),
               HAS_CHAGFORD_OUT=str(tmp), FLAG="SATCTF{chagford_capture_dummy}")
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=90)
    tmp.replace(out)
    return out


def _rogue_zip(seed: str) -> Path:
    """按官方 rogue generator 同一逻辑，产出本队 ref.wav + sat_1..8.wav 附件（约 90MB）。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    out = ATTACH_CACHE / f"rogue_{seed}.zip"
    if out.exists():
        return out
    tmp = ATTACH_CACHE / f"rogue_{seed}_{os.getpid()}.zip.tmp"
    gen = HAS_DIR / "rogue" / "gen_rogue.py"
    from . import tle_gen
    env = dict(os.environ, HAS_ROGUE_SEED=str(seed), HAS_ROGUE_OUT=str(tmp),
               NUM_SATS="7", **tle_gen.env())
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=120)
    tmp.replace(out)
    return out


def _sparc_elf(slug: str, seed: str) -> Path:
    """sparc1/sparc2 附件 test.elf：sparc1 按队替换 COOKIE 4 字节，sparc2 为原镜像。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    out = ATTACH_CACHE / f"{slug}_{seed}_test.elf"
    if out.exists():
        return out
    data = (HAS_DIR / slug / "challenge.elf").read_bytes()
    if slug == "sparc1":
        cookie = hashlib.sha256(seed.encode()).digest()[:4]
        data = data.replace(b"\xde\xad\xbe\xef", cookie)
    tmp = Path(str(out) + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(out)
    return out


def _patch_zip(seed: str) -> Path:
    """patch 附件：按队编译 kit_to.so（随机 paddingBuff 大小）并附地面站接口说明。"""
    pdir = str(HAS_DIR / "patch")
    if pdir not in sys.path:
        sys.path.insert(0, pdir)
    import gen_patch  # noqa: E402
    return gen_patch.patch_zip(seed)


def _phasor_wav(slug: str, flag: str) -> Path:
    """按队生成 BPSK(phasor)/差分QPSK(phasor2) 基带 WAV 附件。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(flag.encode()).hexdigest()[:16]
    out = ATTACH_CACHE / f"{slug}_{key}_challenge.wav"
    if out.exists():
        return out
    gen = HAS_DIR / slug / "gen_wav.py"
    env = dict(os.environ, FLAG=flag, HAS_WAV_OUT=str(out))
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=60)
    return out


def _rbs_m2_zip(seed: str) -> Path:
    """按官方 rbs_m2 generator 逻辑产出本队 signal_0..2.bin 压缩包。"""
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    out = ATTACH_CACHE / f"rbs_m2_{seed}_signals.zip"
    if out.exists():
        return out
    tmp = ATTACH_CACHE / f"rbs_m2_{seed}_{os.getpid()}.zip.tmp"
    gen = HAS_DIR / "rbs_m2" / "gen_rbs_m2.py"
    from . import tle_gen
    env = dict(os.environ, SEED=str(seed), HAS_RBS_OUT=str(tmp), **tle_gen.env())
    subprocess.run([sys.executable, str(gen)], env=env, check=True, timeout=180)
    tmp.replace(out)
    return out


def _nena_wav(seed: str, flag: str) -> Path:
    """按官方 nena generator（GNU Radio 3.7 + python2 调制）产出带本队 flag 的 challenge.wav。

    官方生成链依赖 python2/GNU Radio，服务器上以本地镜像 has2020/nena-gen:local 运行；
    每次生成使用独立临时目录，结束后清理。容器内只写挂载的输出目录。
    """
    ATTACH_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{seed}:{flag}".encode()).hexdigest()[:16]
    out = ATTACH_CACHE / f"nena_{key}_challenge.wav"
    if out.exists():
        return out
    tmpdir = Path(tempfile.mkdtemp(prefix=f"nena_{key}_", dir=str(ATTACH_CACHE)))
    gen_dir = HAS_DIR / "nena" / "generator"
    from . import tle_gen
    tle_file = tle_gen.CONSTELLATION_TLE_PATH
    env = dict(os.environ, SEED=str(seed), FLAG=flag, HAS_TLE_FILE="/data/constellation.tle")
    cname = f"has-nena-{os.getpid()}-{threading.get_ident()}"
    cmd = [
        "docker", "run", "--rm", "--name", cname,
        "-v", f"{gen_dir}:/generator:ro", "-v", f"{tmpdir}:/out",
        "-v", f"{tle_file}:/data/constellation.tle:ro",
        "-e", "SEED", "-e", "FLAG", "-e", "DIR=/out", "-e", "HAS_TLE_FILE",
        "has2020/nena-gen:local", "bash", "-c",
        "mkdir -p /mnt /work && cp -r /generator/. /work/ && "
        "cd /work/utils && python3 setup.py install >/tmp/setup.log 2>&1 && "
        "cd /work && python3 generate.py",
    ]
    try:
        subprocess.run(cmd, env=env, check=True, timeout=180,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wav = tmpdir / "challenge.wav"
        if not wav.exists() or wav.stat().st_size < 10000:
            raise RuntimeError("nena generator produced no wav")
        tmp_final = out.with_suffix(f".{os.getpid()}.wav.tmp")
        shutil.copyfile(wav, tmp_final)
        tmp_final.replace(out)
        return out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        subprocess.run(["docker", "rm", "-f", cname],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _basic_file_tar(flag: str) -> bytes:
    """等价官方 basic-file generator：tar.gz 里放一个 flag.txt。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = (flag + "\n").encode()
        info = tarfile.TarInfo("flag.txt")
        info.size = len(data)
        info.mode = 0o644
        tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def attachment_response(token: str, slug: str, team_id: int):
    """返回某队某题的专属附件（用该队 SEED/FLAG 生成）。"""
    if slug not in DEPLOYED or not DEPLOYED[slug].get("attach_name"):
        return Response(status_code=404)
    with _LOCK:
        st = _get(team_id, token, slug)
    if not st:
        return Response(status_code=404)
    if slug == "antenna":
        p = attachment_path()
        if not p:
            return Response(status_code=404)
        return FileResponse(p, filename="examples.tar.gz", media_type="application/gzip")
    if slug == "attitude":
        try:
            p = _attitude_catalog(st["seed"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="test.txt", media_type="text/plain")
    if slug == "basic-file":
        blob = _basic_file_tar(st["flag"])
        return Response(blob, media_type="application/gzip",
                        headers={"Content-Disposition": 'attachment; filename="flag.tar.gz"'})
    if slug in ("spacebook", "myspace"):
        try:
            p = _spacebook_catalog(st["seed"]) if slug == "spacebook" else _myspace_catalog(st["seed"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="test.txt", media_type="text/plain")
    if slug == "verizon":
        p = HAS_DIR / "verizon" / "static" / "telemetry.xtce"
        if not p.exists():
            return Response(status_code=404)
        return FileResponse(p, filename="telemetry.xtce", media_type="application/xml")
    if slug == "jackson":
        from . import tle_gen
        p = tle_gen.CONSTELLATION_TLE_PATH
        if not p.exists():
            return Response(status_code=404)
        return FileResponse(p, filename="stations.txt", media_type="text/plain")
    if slug == "goose":
        p = HAS_DIR / "goose" / "static" / "LaunchDotCom_Carnac_2.pdf"
        if not p.exists():
            return Response(status_code=404)
        return FileResponse(p, filename="LaunchDotCom_Carnac_2.pdf", media_type="application/pdf")
    if slug == "tweet":
        p = HAS_DIR / "tweet" / "static" / "images.tar"
        if not p.exists():
            return Response(status_code=404)
        return FileResponse(p, filename="images.tar", media_type="application/x-tar")
    if slug in ("phasor", "phasor2"):
        try:
            p = _phasor_wav(slug, st["flag"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="challenge.wav", media_type="audio/wav")
    if slug == "major_tom":
        try:
            p = _major_tom_wav(st["seed"], st["flag"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="challenge.wav", media_type="audio/wav")
    if slug == "modem":
        try:
            p = _modem_notes(st["seed"], st["flag"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="notes.tar.gz", media_type="application/gzip")
    if slug == "leaky":
        try:
            p = _leaky_zip(st["seed"], st["flag"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="leaky.zip", media_type="application/zip")
    if slug == "rfmagic":
        try:
            p = _rfmagic_zip()
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="rfmagic.zip", media_type="application/zip")
    if slug == "chagford":
        try:
            p = _chagford_pcap(st["seed"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="capture.pcap", media_type="application/vnd.tcpdump.pcap")
    if slug == "rogue":
        try:
            p = _rogue_zip(st["seed"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="rogue.zip", media_type="application/zip")
    if slug in ("sparc1", "sparc2"):
        try:
            p = _sparc_elf(slug, st["seed"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="test.elf", media_type="application/octet-stream")
    if slug == "patch":
        try:
            p = _patch_zip(st["seed"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="patch.zip", media_type="application/zip")
    if slug == "rbs_m2":
        try:
            p = _rbs_m2_zip(st["seed"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="rbs_m2_signals.zip", media_type="application/zip")
    if slug == "monroe":
        p = HAS_DIR / "monroe" / "static" / "cosmos.tar.gz"
        if not p.exists():
            return Response(status_code=404)
        return FileResponse(p, filename="cosmos.tar.gz", media_type="application/x-tar")
    if slug == "nena":
        try:
            p = _nena_wav(st["seed"], st["flag"])
        except Exception:
            return Response(status_code=503)
        return FileResponse(p, filename="challenge.wav", media_type="audio/wav")
    return Response(status_code=404)
