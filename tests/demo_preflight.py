"""演示前体检：确认靶场具备完成一次完整攻防演示的全部前置条件。

用法：
    python tests/demo_preflight.py http://127.0.0.1:18080
    python tests/demo_preflight.py http://119.45.187.186:18080

检查项（任一项 FAIL 都不建议开演示）：
  1. 服务健康、三轨道 20 星 20 题齐备
  2. 磁盘水位：同机邻居日志暴涨时建队/判分会 503，critical 必须停演腾空间
  3. 接触窗口闸门开启、蓝军 active（攻防闭环的前提）
  4. 静态资源版本与关键 UI 文案在线
  5. 至少一颗 GEO 星直连（GEO 永远在视野里，是稳定的演示目标）
  6. 能建临时队、nc 代理端口监听、能下发 nc 命令
  7. 五族题库投影不泄露载荷类型（零提示）
"""

from __future__ import annotations

import json
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080"
HOST = BASE.split("//")[1].split(":")[0]

PASS, FAIL, WARN = [], [], []


def check(ok: bool, label: str, detail: str = "") -> None:
    (PASS if ok else FAIL).append(label)
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))


def warn(label: str, detail: str = "") -> None:
    WARN.append(label)
    print(f"[WARN] {label}" + (f" — {detail}" if detail else ""))


def api(path: str, data: dict | None = None) -> dict:
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        BASE + path, data=body,
        headers={"Content-Type": "application/json"} if body else {},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def main() -> None:
    print(f"== 演示前体检 {BASE} ==\n")

    # 1. 健康与星座规模
    try:
        h = api("/api/health")
    except Exception as exc:
        check(False, "服务健康", str(exc))
        return
    check(h.get("ok"), "服务健康")
    check(h.get("satellites") == {"leo": 10, "meo": 10, "geo": 10},
          "三轨道 30 星（LEO 10 / MEO 10 / GEO 10）", str(h.get("satellites")))
    check(h.get("challenges") == 8, "8 类星上载荷", str(h.get("challenges")))

    # 2. 磁盘水位：这是同机邻居日志暴涨时最先崩的地方
    free = int(h.get("disk_free_mb") or 0)
    level = h.get("disk_level") or ("critical" if free < 512 else ("warn" if free < 2048 else "ok"))
    check(h.get("storage_ok") is True and level != "critical",
          "磁盘水位", f"{free} MB / {level}")
    if level == "warn":
        warn("磁盘偏低，演示前建议清理历史日志", f"{free} MB")

    # 3. 形态、闸门与蓝军
    check(h.get("edition") == "range", "演练专业版形态", str(h.get("edition")))
    check(h.get("contact_gate") is True, "接触窗口闸门开启")
    check(h.get("blue_mode") in ("active", "hard"), "蓝军 active", str(h.get("blue_mode")))
    satos = h.get("satos") or {}

    # 4. 静态资源与零提示
    html = urllib.request.urlopen(BASE + "/static/index.html", timeout=15).read().decode("utf-8", "ignore")
    ver = re.search(r"app\.js\?v=([0-9a-z]+)", html)
    check(bool(ver), "静态资源带版本号", ver.group(1) if ver else "no version")
    for token in ("atk-detail-panel", "ad-submit-btn", "contact-timer", "atk-warn", "bridge-blue"):
        check(token in html, f"UI 元素 {token}")
    appjs = urllib.request.urlopen(BASE + "/static/app.js", timeout=15).read().decode("utf-8", "ignore")
    for token in ("hc-stamp", "hc-relay-mark", "/api/has/nodes"):
        check(token in appjs, f"靶场状态同步 {token}")
    catalog = api("/api/challenges")
    leaked = [c for c in catalog if set(c.keys()) - {
        "slug", "id", "seq", "orbit", "satellite_id", "satellite_label", "color"
    }]
    check(not leaked, "题库不泄露载荷类型", f"{len(leaked)} leaked" if leaked else "")

    # 5. GEO 直连星（稳定演示目标）
    uni = api("/api/universe")
    geo_direct = [n["id"] for n in uni.get("nodes", [])
                  if n.get("direct") and n.get("orbit") == "geo"]
    check(len(geo_direct) >= 1, "GEO 直连星", ",".join(geo_direct) or "none")
    direct_total = sum(1 for n in uni.get("nodes", []) if n.get("direct"))
    check(direct_total >= 1, "至少一颗直连星", f"{direct_total} direct")

    # 6. 建队 + nc 代理
    name = f"preflight-{int(__import__('time').time())}"
    try:
        team = api("/api/register", {"name": name, "password": "orbit123"})
        token = team["token"]
        check(True, "建队成功", name)
        state = api("/api/state?token=" + urllib.parse.quote(token))
        nc = (state.get("team") or {}).get("nc_command") or ""
        port = int(nc.split()[-1]) if nc else 0
        check(bool(port), "下发 nc 命令", nc or "none")
        if port:
            # /api/state 会补回 PROXY.start()，监听就绪有几百毫秒竞态，重试几次。
            connected, last = False, ""
            for _ in range(6):
                try:
                    with socket.create_connection((HOST, port), timeout=2):
                        connected = True
                        break
                except OSError as exc:
                    last = str(exc)
                    __import__("time").sleep(0.4)
            check(connected, "nc 代理端口监听", f"{HOST}:{port}" if connected else last)
        # 体检不能留垃圾：清掉自建的临时队，避免把 21 个端口池占满。
        try:
            api("/api/ops/cleanup-test-teams", {})
            if port:
                # 清理必须同步关掉旧监听，否则复用端口的新队伍会连到已删队伍的 handler。
                closed, last_err = False, ""
                for _ in range(5):
                    try:
                        with socket.create_connection((HOST, port), timeout=1):
                            __import__("time").sleep(0.3)
                    except OSError as exc:
                        closed, last_err = True, str(exc)
                        break
                check(closed, "清理临时队后代理端口已释放（无需重启）",
                      last_err or f"{HOST}:{port} still accepting")
        except Exception:
            pass  # 从公网调会被拒绝（仅回环），不影响体检结论
    except Exception as exc:
        check(False, "建队 / nc 代理", str(exc))

    print(f"\n== 结果：{len(PASS)} PASS / {len(FAIL)} FAIL / {len(WARN)} WARN ==")
    if WARN:
        print("警告：" + "; ".join(WARN))
    if FAIL:
        print("不通过：" + "; ".join(FAIL))
        sys.exit(1)
    print("可以开演示。")


if __name__ == "__main__":
    main()
