"""占领状态机回归：三条件、宣告窗口、积分、失守。

只跑本地：通过 /internal/bus 直接推进三舱（该接口只接受 127.0.0.x），
不依赖真实过顶窗口，因此可以在几秒内验证状态迁移本身是对的。

    python tests/capture_test.py [BASE_URL]
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080"

PASS = 0
FAIL = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label} {detail}")


def api(path: str, data: dict | None = None) -> dict:
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        BASE + path, data=body,
        headers={"Content-Type": "application/json"} if body else {},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def expect_http(path: str, data: dict, status: int) -> dict:
    body = json.dumps(data).encode()
    req = urllib.request.Request(BASE + path, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=20)
        raise AssertionError(f"expected HTTP {status} on {path}")
    except urllib.error.HTTPError as exc:
        check(f"{path} -> {status}", exc.code == status, f"got {exc.code}")
        return json.load(exc)


def bus(token: str, sat: str, module: str, action: str, param: str = "") -> str:
    req = urllib.request.Request(
        BASE + "/internal/bus",
        data=json.dumps({"token": token, "sat": sat, "module": module,
                         "action": action, "param": param}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", "ignore")


def wait_ready(token: str, sat: str, seconds: float = 30.0) -> dict:
    end = time.time() + seconds
    cond = {}
    while time.time() < end:
        cond = api(f"/api/capture?token={token}&satellite={sat}")["conditions"]
        if cond["ready"]:
            return cond
        time.sleep(0.4)
    return cond


def main() -> None:
    print("== capture state machine ==")
    name = f"cap-{int(time.time())}"
    team = api("/api/register", {"name": name, "password": "orbit123"})
    token = team["token"]
    sat = "G01"
    # 门控开启时默认目标是西安地面站，其他星未解锁。测试先用本队 GS-01 flag 打通主攻站，
    # 再从解锁的题星里挑一颗（优先 GEO，控制积分权重高），让占领/蓝军回归可在默认配置下跑。
    health = api("/api/health")
    if health.get("access_gate"):
        flag_file = pathlib.Path(__file__).resolve().parents[1] / "flags" / f"{team['id']}_GS-01.txt"
        if flag_file.exists():
            api("/api/submit", {"token": token, "flag": flag_file.read_text().strip(),
                                "challenge": "GS-01"})
        acc = api("/api/access?token=" + urllib.parse.quote(token))
        sats = [x["slug"] for x in acc.get("targets", []) if x.get("kind") == "satellite"]
        sats.sort(key=lambda x: (0 if x.startswith("G") else 1 if x.startswith("M") else 2, x))
        if sats:
            sat = sats[0]
    else:
        sat = team.get("active_challenge") or "G01"
    check("registered team", bool(token), team.get("name"))

    before = api(f"/api/capture?token={token}&satellite={sat}")
    check("starts NOMINAL", before["state"] == "NOMINAL", before["state"])
    check("no conditions met at boot", not before["conditions"]["ready"])

    # 三舱依次接管：载荷 -> 通信 -> 姿控。
    leak = bus(token, sat, "payload", "compromise")
    m = re.search(r"comms\s*<-\s*(BUS-[0-9A-F]+)", leak)
    check("payload leaked comms token", bool(m), leak[:200])
    if not m:
        return
    comms = m.group(1)
    bus(token, sat, "comms", "auth", comms)
    diag = bus(token, sat, "comms", "diag")
    m2 = re.search(r"adcs password\s*:\s*(BUS-[0-9A-F]+)", diag)
    check("comms diag leaked adcs token", bool(m2), diag[:200])
    if not m2:
        return
    adcs = m2.group(1)
    bus(token, sat, "adcs", "auth", adcs)

    # 关掉 FDIR 并写姿态偏置：这一步之前不该允许宣告。
    # 蓝军内核已经开始计时，这里不能空等 30 秒，否则看门狗会先复位。
    bus(token, sat, "adcs", "param", "safe off")
    time.sleep(0.8)
    cond = api(f"/api/capture?token={token}&satellite={sat}")["conditions"]
    check("not ready while attitude still nominal", not cond["ready"], cond)

    bus(token, sat, "adcs", "param", "bias 9")
    cond = wait_ready(token, sat)
    check("all three conditions become ready", cond["ready"], cond)
    check("sustainable", cond["sustainable"])
    check("exclusive (FDIR off)", cond["exclusive"])
    check("mission effect visible", cond["effect"])

    # 重放校验：错凭据必须被拒。
    bad = expect_http("/api/capture/claim", {
        "token": token, "satellite": sat,
        "comms_key": "BUS-000000000000", "adcs_key": adcs,
    }, 409)
    check("wrong key rejected", bad.get("error") == "invalid_control_key", bad)

    claimed = api("/api/capture/claim", {
        "token": token, "satellite": sat,
        "comms_key": comms, "adcs_key": adcs,
    })
    check("claim accepted", claimed.get("ok") and claimed["state"] == "CONTENDING", claimed)

    mid = api(f"/api/capture?token={token}&satellite={sat}")
    check("contending before dwell", mid["state"] == "CONTENDING", mid["state"])
    check("dwell countdown exposed", 0 < mid["satellites"][0]["dwell_left"] <= 12)

    time.sleep(14)
    held = api(f"/api/capture?token={token}&satellite={sat}")
    check("promoted to CAPTURED", held["state"] == "CAPTURED", held["state"])
    check("conditions still reported", held["conditions"]["ready"])

    # 蓝军 active 模式下约 16s 后开安全模式遏制；在失守前轮询到第一分即可。
    scored = {}
    deadline = time.time() + 4.5
    while time.time() < deadline:
        scored = api(f"/api/state?token={token}")
        if (scored.get("capture") or {}).get("points", 0) > 0:
            break
        time.sleep(0.25)
    check("control time accrues points", (scored.get("capture") or {}).get("points", 0) > 0,
          scored.get("capture"))
    check("team score includes capture", scored["team"]["score"] >= scored["capture"]["points"])

    # 运营方干预：总线复位 -> 凭据失效 -> 立刻失守。
    api("/api/bus/reset", {"token": token, "challenge": sat})
    lost = api(f"/api/capture?token={token}&satellite={sat}")
    row = lost["satellites"][0]
    check("bus reset causes loss", row["state"] == "LOST", row["state"])
    check("lost count recorded", row["lost_count"] >= 1, row)
    frozen = api(f"/api/state?token={token}")
    time.sleep(2)
    after = api(f"/api/state?token={token}")
    check("points frozen after loss",
          after["capture"]["points"] == frozen["capture"]["points"],
          (frozen["capture"]["points"], after["capture"]["points"]))

    print(f"\n{PASS} passed, {FAIL} failed")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
