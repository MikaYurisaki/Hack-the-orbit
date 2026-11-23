"""过境切换与会话检查点迁移测试。

用法：
    python tests/handover_test.py [BASE_URL] [等待秒数]

需要服务以可复现演示时刻启动，例如：
    RANGE_SIM_SPEED=3 RANGE_SIM_START_ISO=2026-11-23T10:30:00Z uvicorn app.main:app --port 18080

测试流程：
1. 新建队伍、选择弱 PRNG 题，领取两个 token 并恢复 LCG 状态；
2. 保持 TCP 连接等待真实服务星切换，验证旧连接收到 HANDOVER 提示；
3. 重连后验证靶标返回 SESSION RESUMED；
4. 用切换前预测的下一个 token 通过 AUTH，证明会话状态跨星迁移；
5. 提交 flag 并检查切换事件已入库。
"""

from __future__ import annotations

import json
import re
import socket
import sys
import time
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080"
WAIT_SECONDS = int(sys.argv[2]) if len(sys.argv) > 2 else 150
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
    link = api("/api/link")
    assert link["orbit"] == "leo", "handover test requires LEO active"
    if not link.get("next_handover"):
        print("[SKIP] no handover predicted in the next 40 simulation minutes")
        return

    assert wait_visible(), "no visible satellite within timeout"
    team = api("/api/team", {"name": "handover-test"})
    token, port = team["token"], team["proxy_port"]
    api("/api/challenge", {"token": token, "slug": "L03-01"})

    sock = socket.create_connection((HOST, port), timeout=15)
    out = drain(sock, 1.5)
    sock.sendall(b"TOKEN\n")
    time.sleep(0.5)
    out += drain(sock, 2.0)
    match = re.search(r"TOKEN (\d+) (\d+)", out)
    assert match, f"no token issued: {out[:300]}"
    t1, t2 = map(int, match.groups())

    modulus, multiplier, increment = 1 << 32, 1103515245, 12345
    x1 = None
    for low in range(1 << 16):
        candidate = (t1 << 16) | low
        if ((multiplier * candidate + increment) % modulus) >> 16 == t2:
            x1 = candidate
            break
    assert x1 is not None, "could not recover LCG state"
    x2 = (multiplier * x1 + increment) % modulus
    prediction = ((multiplier * x2 + increment) % modulus) >> 16
    initial_seq = api("/api/link")["handover_seq"]
    print(f"[INFO] serving={link['satellite_id']} seq={initial_seq} predicted next token={prediction}")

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
    assert current["handover_seq"] > initial_seq, current
    assert wait_visible(), "no visible satellite for checkpoint resume"
    resumed = socket.create_connection((HOST, port), timeout=15)
    banner = drain(resumed, 1.5)
    assert "SESSION RESUMED" in banner, banner[:400]
    print("[PASS] session resumed from checkpoint")

    # 真实链路有丢包且切换可能连续发生：失败时区分"命令丢了"与"状态已推进"两种情况。
    flag_match = None
    reply = ""
    for _ in range(4):
        resumed.sendall(f"AUTH {prediction}\n".encode())
        time.sleep(0.5)
        reply = drain(resumed, 2.0)
        flag_match = re.search(r"FLAG: (SATCTF\{[0-9A-F]+\})", reply)
        if flag_match:
            break
        if "AUTH failed" in reply:
            x2 = (multiplier * x2 + increment) % modulus
            prediction = ((multiplier * x2 + increment) % modulus) >> 16
    resumed.close()
    assert flag_match, f"AUTH failed after handover: {reply[:400]}"
    result = api("/api/submit", {"token": token, "flag": flag_match.group(1), "challenge": "L03-01"})
    assert result["correct"], result
    print("[PASS] pre-handover token prediction still valid after state migration")

    handovers = [e for e in api("/api/events?limit=50") if e["type"] == "handover"]
    assert handovers, "handover event not persisted"
    print(f"[PASS] handover audit recorded: {handovers[0]['payload']}")
    print("\nHANDOVER TEST PASSED")


if __name__ == "__main__":
    main()
