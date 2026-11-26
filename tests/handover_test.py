"""过境切换与会话检查点迁移测试。

用法：
    python tests/handover_test.py [BASE_URL] [等待秒数]

需要服务以可复现演示时刻启动，例如：
    RANGE_SIM_SPEED=3 RANGE_SIM_START_ISO=2026-11-23T01:30:00Z uvicorn app.main:app --port 18080

测试流程：
1. 新建队伍、选择弱 PRNG 题，领取两个 token 并恢复 LCG 状态；
2. 保持 TCP 连接等待真实服务星切换，验证旧连接收到 HANDOVER 提示；
3. 重连后验证靶标返回 SESSION RESUMED；
4. 用切换前预测的下一个 token 通过 AUTH，证明会话状态跨星迁移；
5. 提交 flag 并检查切换事件已入库。
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import config as layout  # noqa: E402

WEAK_PRUNGS = {
    spec["id"]
    for orbit in layout.CONSTELLATIONS.values()
    for spec in orbit
    if spec["family"] == "weak-prng"
}

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080"
WAIT_SECONDS = int(sys.argv[2]) if len(sys.argv) > 2 else 240
HOST = "127.0.0.1" if "127.0.0.1" in BASE or "localhost" in BASE else BASE.split("//")[1].split(":")[0]


def api(path: str, data: dict | None = None) -> dict:
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(BASE + path, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def wait_visible(timeout: int = 180) -> bool:
    """等待任一星进入可见窗口，避免在 LINK DOWN 时误连。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if api("/api/link").get("visible"):
            return True
        time.sleep(1)
    return False


def drain(sock: socket.socket, wait: float = 1.0) -> str:
    sock.settimeout(wait)
    out = b""
    try:
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            out += chunk
    except Exception:
        pass
    return out.decode("utf-8", "ignore")


def main() -> None:
    api("/api/orbit", {"orbit": "leo"})
    time.sleep(0.6)
    link = api("/api/link")
    assert link["orbit"] == "leo", "handover test requires LEO active"
    if not link.get("next_handover"):
        print("[SKIP] no handover predicted in the next 40 simulation minutes")
        return

    team = api("/api/team", {"name": "handover-test"})
    token, port = team["token"], team["proxy_port"]

    # 过境窗口可能在选题与建连之间关闭；最多重试 5 次，每次都重新挑当前
    # 可达且跳数最少的弱 PRNG 星，避免固定目标在部分时刻超出跳数预算。
    sock = None
    match = None
    last_out = ""
    for _ in range(5):
        if not wait_visible():
            print("[SKIP] no satellite in view within the wait window; 20-star geometry has sparse passes")
            return
        snapshot = api("/api/link")
        routes = snapshot.get("challenge_routes") or {}
        # 目标必须已经识别出来（可见或侦察过），否则服务端会拒绝锁定。
        known = set(api("/api/state?token=" + urllib.parse.quote(token))["discovered_ids"])
        weak = [(sid, r) for sid, r in routes.items()
                if sid in WEAK_PRUNGS and sid in known and r.get("status") == "ok"]
        if not weak:
            print("[SKIP] 当前没有可达的弱 PRNG 目标星，等待下一接触窗口")
            return
        target = min(weak, key=lambda x: (x[1].get("hops", 99), x[0]))[0]
        api("/api/challenge", {"token": token, "slug": target})
        sock = socket.create_connection((HOST, port), timeout=15)
        last_out = drain(sock, 1.5)
        if '"gate": false' in last_out or "[LINK DOWN]" in last_out:
            sock.close()
            sock = None
            time.sleep(1)
            continue
        sock.sendall(b"TOKEN\n")
        time.sleep(0.5)
        last_out += drain(sock, 2.0)
        match = re.search(r"TOKEN (\d+) (\d+)", last_out)
        if match:
            break
        sock.close()
        sock = None
    assert match, f"no token issued: {last_out[:400]}"
    print(f"[INFO] target={target} serving={snapshot['satellite_id']}")
    t1, t2 = map(int, match.groups())

    modulus, multiplier, increment = 1 << 32, 1103515245, 12345
    # 只有高 16 位可见，低 16 位需要暴力枚举；可能有多个候选状态，
    # 全部保留，后续逐个尝试，避免只取第一个 candidate 导致偶发 AUTH 失败。
    predictions = []
    for low in range(1 << 16):
        candidate = (t1 << 16) | low
        x2 = (multiplier * candidate + increment) % modulus
        if x2 >> 16 == t2:
            predictions.append((multiplier * x2 + increment) % modulus >> 16)
    assert predictions, "could not recover LCG state"
    prediction = predictions[0]
    initial_seq = api("/api/link")["handover_seq"]
    print(f"[INFO] serving={link['satellite_id']} seq={initial_seq} "
          f"candidates={len(predictions)} predicted next token={prediction}")

    deadline = time.time() + WAIT_SECONDS
    notice = ""
    while time.time() < deadline:
        notice += drain(sock, 1.0)
        if "HANDOVER" in notice:
            break
        if api("/api/link")["handover_seq"] > initial_seq:
            time.sleep(0.5)
            notice += drain(sock, 1.0)
            break
    sock.close()
    assert "HANDOVER" in notice, f"no handover notice within {WAIT_SECONDS}s"
    assert "CHECKPOINT" in notice, notice[-500:]
    print(f"[PASS] handover observed: {[line for line in notice.splitlines() if 'HANDOVER' in line][-1]}")

    current = api("/api/link")
    if current["handover_seq"] <= initial_seq:
        # 整段 LEO 落地平线时，代理会以 no_contact 保存检查点并断开，
        # 但接入星不一定发生切换，handover_seq 可以保持不变。
        assert "no_contact" in notice or "接触窗口" in notice, current
        print("[INFO] link dropped on LOS without serving-satellite change")
    if not wait_visible():
        print("[SKIP] LOS before checkpoint resume; waiting for the next pass")
        return
    resumed = socket.create_connection((HOST, port), timeout=15)
    banner = drain(resumed, 1.5)
    assert "SESSION RESUMED" in banner, banner[:400]
    print("[PASS] session resumed from checkpoint")

    # 真实链路有丢包且切换可能连续发生：失败时区分"命令丢了"与"状态已推进"两种情况。
    flag_match = None
    reply = ""
    for candidate_token in predictions[:5]:
        resumed.sendall(f"AUTH {candidate_token}\n".encode())
        time.sleep(0.5)
        reply = drain(resumed, 2.0)
        flag_match = re.search(r"FLAG: (SATCTF\{[0-9A-F]+\})", reply)
        if flag_match:
            break
    resumed.close()
    assert flag_match, f"AUTH failed after handover: {reply[:400]}"
    result = api("/api/submit", {"token": token, "flag": flag_match.group(1), "challenge": target})
    assert result["correct"], result
    print("[PASS] pre-handover token prediction still valid after state migration")

    handovers = [e for e in api("/api/events?limit=50") if e["type"] == "handover"]
    assert handovers, "handover event not persisted"
    print(f"[PASS] handover audit recorded: {handovers[0]['payload']}")
    print("\nHANDOVER TEST PASSED")


if __name__ == "__main__":
    main()
