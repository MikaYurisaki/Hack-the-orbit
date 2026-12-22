"""蓝军内核回归：检测 → 安全模式遏制 → 看门狗复位与凭据轮换。

    python tests/blue_test.py [BASE_URL]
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


def blue_row(token: str, sat: str) -> dict:
    data = api(f"/api/blue?token={token}&satellite={sat}")
    rows = data.get("rows") or []
    return ({**data, "row": rows[0]} if rows else data)


def wait_until(fn, seconds: float):
    end = time.time() + seconds
    while time.time() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.5)
    return None


def main() -> None:
    print("== blue team kernel ==")
    team = api("/api/register", {"name": f"blue-{int(time.time())}", "password": "orbit123"})
    token = team["token"]
    sat = team["active_challenge"]
    # 门控开启时默认目标是西安地面站；蓝军三舱只作用于题星，
    # 先用本队 GS-01 flag 解锁主攻站，再选一颗已解锁的 GEO/MEO 题星。
    health0 = api("/api/health")
    if health0.get("access_gate"):
        flag_file = pathlib.Path(__file__).resolve().parents[1] / "flags" / f"{team['id']}_GS-01.txt"
        if flag_file.exists():
            api("/api/submit", {"token": token, "flag": flag_file.read_text().strip(),
                                "challenge": "GS-01"})
        acc = api("/api/access?token=" + urllib.parse.quote(token))
        sats = [x["slug"] for x in acc.get("targets", []) if x.get("kind") == "satellite"]
        sats.sort(key=lambda x: (0 if x.startswith("G") else 1 if x.startswith("M") else 2, x))
        if sats:
            sat = sats[0]
    status = api(f"/api/blue?token={token}&satellite={sat}")
    check("blue mode reported", status.get("mode") in ("off", "observe", "active", "hard"),
          status)
    if status.get("mode") not in ("active", "hard"):
        print("[SKIP] 蓝军处于 observe/off 模式，不做遏制回归")
        return

    health = api("/api/health")
    check("health exposes blue mode", health.get("blue_mode") == status.get("mode"), health)

    leak = bus(token, sat, "payload", "compromise")
    m = re.search(r"comms\s*<-\s*(BUS-[0-9A-F]+)", leak)
    check("payload leaked comms token", bool(m), leak[:160])
    if not m:
        return
    comms = m.group(1)
    bus(token, sat, "comms", "auth", comms)
    diag = bus(token, sat, "comms", "diag")
    m2 = re.search(r"adcs password\s*:\s*(BUS-[0-9A-F]+)", diag)
    check("comms diag leaked adcs token", bool(m2), diag[:160])
    if not m2:
        return
    adcs = m2.group(1)
    bus(token, sat, "adcs", "auth", adcs)
    bus(token, sat, "adcs", "param", "safe off")
    bus(token, sat, "adcs", "param", "bias 9")

    ready = None
    for _ in range(40):
        cond = api(f"/api/capture?token={token}&satellite={sat}")["conditions"]
        if cond.get("ready"):
            ready = cond
            break
        time.sleep(0.5)
    check("capture conditions ready", bool(ready), cond)
    api("/api/capture/claim", {
        "token": token, "satellite": sat,
        "comms_key": comms, "adcs_key": adcs,
    })
    alerted = wait_until(
        lambda: blue_row(token, sat).get("row", {}).get("threat") == "ALERT"
        and "ALERT" or None,
        12.0,
    )
    check("threat escalates to ALERT", bool(alerted))

    contained = wait_until(
        lambda: blue_row(token, sat).get("row", {}).get("last_action") == "CONTAIN"
        and "CONTAIN" or None,
        float(status.get("contain_sec", 16)) + 12.0,
    )
    check("FDIR contains satellite", bool(contained))

    module = api(f"/api/bus?token={token}&sat={sat}")["module"]
    check("safe mode forced back on", module.get("safe_mode") is True, module)
    capture = api(f"/api/capture?token={token}&satellite={sat}")
    check("containment breaks capture", capture.get("state") == "LOST", capture.get("state"))

    recovered = wait_until(
        lambda: blue_row(token, sat).get("row", {}).get("last_action") == "RECOVER"
        and "RECOVER" or None,
        float(status.get("recover_sec", 28)) + 12.0,
    )
    check("watchdog recovers satellite", bool(recovered))

    module = api(f"/api/bus?token={token}&sat={sat}")["module"]
    check("attitude recovered", module.get("attitude_state") == "NOMINAL", module)
    check("three bays revoked", not any(module.get("stages", {}).values()), module)
    check("credentials rotated", int(module.get("credential_epoch", 0)) >= 1, module)

    rotated = bus(token, sat, "payload", "compromise")
    m3 = re.search(r"comms\s*<-\s*(BUS-[0-9A-F]+)", rotated)
    check("new token differs from old", bool(m3 and m3.group(1) != comms), rotated[:160])
    if m3:
        rejected = expect_http("/api/capture/claim", {
            "token": token, "satellite": sat,
            "comms_key": comms, "adcs_key": adcs,
        }, 409)
        check("old keys rejected after rotation", rejected.get("error") == "invalid_control_key",
              rejected)

    events = api("/api/events?limit=80")
    kinds = {e.get("type") for e in events}
    check("blue actions audited", {"blue_contain", "blue_recover"} <= kinds, sorted(kinds))

    print(f"\n{PASS} passed, {FAIL} failed")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
