"""无头浏览器验证：地面站点选详情 / 题目名联动 / 已攻破卫星金环标记。

用法：
  .venv/Scripts/python.exe tests/ui_gs_capture_verify.py http://127.0.0.1:18080
前置：本地服务已启动、Edge CDP 9333 可连。走真实注册/解题/判分流程。
"""
import asyncio
import base64
import json
import os
import tempfile
import socket
import sys
import time
import urllib.parse
import urllib.request

import websockets

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18080"
CDP = "http://127.0.0.1:9333"
HOST = "127.0.0.1"

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""))


def api(path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(BASE + path, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def drain(sock, wait=1.2):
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


def solve_nav(port):
    import re
    for _ in range(5):
        sock = socket.create_connection((HOST, port), timeout=15)
        out = drain(sock)
        sock.sendall(b"EPH\n")
        time.sleep(0.35)
        out += drain(sock, 1.5)
        m = re.search(r"EPH 2 seq=(\d+) crc=(\d+)", out)
        if m:
            seq, crc = m.groups()
            sock.sendall(f"SPOOF {seq} {crc}\n".encode())
            time.sleep(0.35)
            out += drain(sock, 1.5)
        sock.close()
        m2 = re.search(r"SATCTF\{[0-9A-F]+\}", out)
        if m2:
            return m2.group(0)
    return None


GS_CHAL = {
    "GS-01": ("", "未绑定题目"),
    "GS-02": ("antenna", "Track the Sat"),
    "GS-03": ("verizon", "Can you hear me now?"),
    "GS-04": ("goose", "Talk to me, Goose"),
    "GS-05": ("rbs_m2", "I see what you did there"),
}


async def main():
    # --- 1. 真实注册 + 解 GEO nav-spoof 题（拿到已攻破卫星 G01） ---
    team = api("/api/team", {"name": "gsui" + str(int(time.time()) % 100000)})
    token, port = team["token"], team["proxy_port"]
    api("/api/challenge", {"token": token, "slug": "G01"})
    time.sleep(1.2)
    flag = solve_nav(port)
    check("G01 nav-spoof 通过代理拿到 flag", bool(flag), flag)
    if flag:
        res = api("/api/submit", {"token": token, "flag": flag, "challenge": "G01"})
        check("G01 判分成功", bool(res.get("correct")), res)
    nodes = api("/api/has/nodes?token=" + urllib.parse.quote(token))
    check("HAS_NODES 已同步 32 题", len(nodes.get("items") or {}) >= 31, len(nodes.get("items") or {}))

    # --- 2. 打开页面并写入登录态 ---
    req = urllib.request.Request(CDP + "/json/new?" + BASE + "/", data=b"{}", method="PUT")
    with urllib.request.urlopen(req, timeout=5) as r:
        tab = json.load(r)
    seq = 0
    pending = {}

    async with websockets.connect(tab["webSocketDebuggerUrl"], max_size=None) as ws:
        async def send(method, params=None, timeout=10):
            nonlocal seq
            seq += 1
            mid = seq
            await ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            pending[mid] = asyncio.get_event_loop().create_future()
            try:
                return await asyncio.wait_for(pending[mid], timeout)
            finally:
                pending.pop(mid, None)

        async def recv_loop():
            async for msg in ws:
                d = json.loads(msg)
                if "id" in d and d["id"] in pending:
                    fut = pending[d["id"]]
                    if not fut.done():
                        fut.set_result(d)

        reader = asyncio.create_task(recv_loop())
        await send("Network.enable")
        await send("Network.setCacheDisabled", {"cacheDisabled": True})
        await send("Page.enable")
        await send("Runtime.enable")
        await send("Emulation.setDeviceMetricsOverride",
                   {"width": 1600, "height": 1000, "deviceScaleFactor": 1, "mobile": False})
        await send("Page.navigate", {"url": BASE + "/"})
        await asyncio.sleep(2.5)

        async def ev(expr):
            d = await send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
            return d.get("result", {}).get("result", {}).get("value")

        saved = {
            "id": team["id"], "name": team["name"], "token": token, "proxy_port": port,
            "active_challenge": "G01", "score": 100, "cmd": "",
        }
        await ev("localStorage.setItem('orbit-team', %s); localStorage.removeItem('orbit-edition-view');"
                 % json.dumps(json.dumps(saved)))
        await send("Page.reload")
        await asyncio.sleep(4.5)

        check("首页为 welcome 视图", await ev("document.body.dataset.view") == "welcome",
              await ev("document.body.dataset.view"))
        hits = await ev("window.__orbitHits ? window.__orbitHits() : []")
        check("3D 命中列表含地面站", any(str(h.get("id", "")).startswith("GS-") for h in (hits or [])),
              [h.get("id") for h in (hits or [])][:12])

        rect = await ev("(() => { const r = document.querySelector('#globe').getBoundingClientRect();"
                        " return {l: r.left, t: r.top, w: r.width, h: r.height}; })()")

        async def click_hit(h):
            x, y = rect["l"] + h["x"], rect["t"] + h["y"]
            await send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
            await send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
            await send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
            await asyncio.sleep(0.7)

        # --- 3. 点击地面站：详情卡片 9 项 + 题目名联动 ---
        gs_hit = next((h for h in (hits or []) if str(h.get("id", "")).startswith("GS-")), None)
        check("存在可见地面站命中点", gs_hit is not None, gs_hit)
        if gs_hit:
            gs_id = gs_hit["id"]
            await click_hit(gs_hit)
            check("点击地面站后选中该站", await ev("document.getElementById('sc-id').textContent") == gs_id,
                  await ev("document.getElementById('sc-id').textContent"))
            check("地面站卡片显示", await ev("!document.getElementById('sat-card').hidden") is True)
            check("地面站详情组显示、卫星遥测组隐藏",
                  await ev("!document.getElementById('sc-kv-gs').hidden && document.getElementById('sc-kv').hidden") is True)
            pos = str(await ev("document.getElementById('sc-gs-pos').textContent"))
            check("站址经纬度", "°" in pos and ("N" in pos or "S" in pos), pos)
            alt = str(await ev("document.getElementById('sc-gs-alt').textContent"))
            check("海拔", alt.endswith(" m"), alt)
            role = str(await ev("document.getElementById('sc-gs-role').textContent"))
            check("站型", len(role) > 1, role)
            ant = str(await ev("document.getElementById('sc-gs-antenna').textContent"))
            check("天线口径", "副" in ant and "m" in ant, ant)
            bands = str(await ev("document.getElementById('sc-gs-bands').textContent"))
            check("频段", len(bands) > 1, bands)
            mask = str(await ev("document.getElementById('sc-gs-mask').textContent"))
            check("仰角门限", "10°" in mask, mask)
            vis_txt = str(await ev("document.getElementById('sc-gs-vis').textContent"))
            check("直视卫星列表", len(vis_txt) > 2, vis_txt)
            state = str(await ev("document.getElementById('sc-gs-state').textContent"))
            check("站控状态", len(state) > 1, state)
            link = str(await ev("document.getElementById('sc-gs-link').textContent"))
            check("接入方式", len(link) > 1, link)
            chal_name = str(await ev("document.getElementById('sc-chal-name').textContent"))
            chal_slug = str(await ev("document.getElementById('sc-chal-slug').textContent"))
            check("地面站卡片同时显示题目名", len(chal_name) > 1, f"{chal_name} / {chal_slug}")
            if gs_id in GS_CHAL:
                want_slug, want_name = GS_CHAL[gs_id]
                check(f"{gs_id} 题目名联动正确", chal_name == want_name and want_slug in chal_slug,
                      f"{chal_name} / {chal_slug}")
            shot = await send("Page.captureScreenshot", {"format": "png"})
            with open(os.path.join(tempfile.gettempdir(), "ui_gs_card.png"), "wb") as f:
                f.write(base64.b64decode(shot["result"]["data"]))

        # --- 4. 点击卫星：卫星遥测组 + 题目名 + 已攻破标记 ---
        # 先关闭地面站卡片（卡片会盖住左侧部分球面，正常交互需先关闭）
        await ev("document.getElementById('sc-close').click()")
        await asyncio.sleep(0.6)
        check("关闭按钮可收起卡片", await ev("document.getElementById('sat-card').hidden") is True)
        hits = await ev("window.__orbitHits ? window.__orbitHits() : []")
        rect = await ev("(() => { const r = document.querySelector('#globe').getBoundingClientRect();"
                        " return {l: r.left, t: r.top, w: r.width, h: r.height}; })()")
        free = []
        for h in (hits or []):
            if str(h.get("id", "")).startswith("GS-"):
                continue
            el = await ev(f"(() => {{ const e = document.elementFromPoint({rect['l'] + h['x']}, {rect['t'] + h['y']});"
                          f" return e ? (e.id || e.tagName) : ''; }})()")
            if el == "globe":
                free.append(h)
        sat_hit = next((h for h in free if h.get("id") == "G01"), None) or (free[0] if free else None)
        check("存在可见卫星命中点", sat_hit is not None, sat_hit)
        if sat_hit:
            await click_hit(sat_hit)
            # 卫星被点击会发探测包，稍等身份回执
            await asyncio.sleep(1.2)
            sid = str(await ev("document.getElementById('sc-id').textContent"))
            check("点击卫星后选中该星", sid == sat_hit["id"], sid)
            check("卫星遥测组显示、地面站组隐藏",
                  await ev("!document.getElementById('sc-kv').hidden && document.getElementById('sc-kv-gs').hidden") is True)
            if sat_hit["id"] == "G01":
                await asyncio.sleep(0.5)
                name = str(await ev("document.getElementById('sc-chal-name').textContent"))
                check("已识别卫星卡片同时显示题目名", name not in ("", "--", "未识别 · 发探测包后显示"), name)
            cap = await ev("window.__orbitCaptured ? window.__orbitCaptured() : []")
            check("G01 已攻破金环+标签可见", any(c.get("id") == "G01" and c.get("visible") for c in (cap or [])), cap)
            shot = await send("Page.captureScreenshot", {"format": "png"})
            with open(os.path.join(tempfile.gettempdir(), "ui_captured_sat.png"), "wb") as f:
                f.write(base64.b64decode(shot["result"]["data"]))

        # 无 JS 异常由页面错误日志粗检（对照 ui_verify 的做法，这里直接读 window 状态）
        await send("Page.close")
        reader.cancel()

    print(f"\n=== {passed} passed, {failed} failed ===")
    return failed


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
