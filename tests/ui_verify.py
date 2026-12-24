"""无头浏览器交互验证：形态预览切换 / CONSOLE 凭证命令 / 链路告警弹窗。

用途：改完前端后在本地实例上跑一遍，确认 DOM 与交互真实存在，而不是靠猜。
不依赖 playwright/puppeteer，只用标准库 + websockets（项目 venv 已装）。

用法：
  .venv/Scripts/python.exe tests/ui_verify.py http://127.0.0.1:18083
"""
import asyncio
import json
import sys
import time
import urllib.request

import websockets

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18083"
CDP = "http://127.0.0.1:9333"

results = []
passed = 0
failed = 0


def check(name, ok, detail=""):
    global passed, failed
    (results.append((True, name)) if ok else results.append((False, name)))
    if ok:
        passed += 1
    else:
        failed += 1
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""))


async def main():
    # 新建标签页
    req = urllib.request.Request(CDP + "/json/new?" + BASE + "/", data=b"{}", method="PUT")
    with urllib.request.urlopen(req, timeout=5) as r:
        tab = json.load(r)
    ws_url = tab["webSocketDebuggerUrl"]
    seq = 0
    pending = {}

    async with websockets.connect(ws_url, max_size=None) as ws:
        async def send(method, params=None, timeout=8):
            nonlocal seq
            seq += 1
            mid = seq
            await ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            loop = asyncio.get_event_loop()
            future = loop.create_future()
            pending[mid] = future
            try:
                return await asyncio.wait_for(future, timeout)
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
        await send("Page.navigate", {"url": BASE + "/"})
        await asyncio.sleep(3)

        async def evaluate(expr):
            d = await send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
            return d.get("result", {}).get("result", {}).get("value")

        # --- 0. 形态基线（服务端 range） ---
        health = json.loads(urllib.request.urlopen(BASE + "/api/health", timeout=5).read())
        check("服务端形态为 range", health.get("edition") == "range", health.get("edition"))
        ver = await evaluate("document.querySelector('script[type=module]').src")
        check("静态资源为 v=9o", "v=9o" in str(ver), ver)

        # --- 1. 形态徽标可点 + 预览切换 ---
        badge_tag = await evaluate("document.getElementById('edition-badge').tagName")
        check("形态徽标是 button", badge_tag == "BUTTON", badge_tag)
        label0 = await evaluate("document.getElementById('edition-badge').textContent")
        check("初始标签为演练专业版", "演练" in str(label0), label0)
        hidden0 = await evaluate("getComputedStyle(document.getElementById('ad-submit-btn')).display")
        check("演练版也显示 flag 提交框（不因形态隐藏）", hidden0 != "none", hidden0)
        console0 = await evaluate("getComputedStyle(document.querySelector('.atk-detail-panel')).display")
        check("演练版显示攻击页题目详情区", console0 != "none", console0)

        # 点击徽标切到 CTF 预览
        await evaluate("document.getElementById('edition-badge').click()")
        await asyncio.sleep(0.5)
        label1 = await evaluate("document.getElementById('edition-badge').textContent")
        check("点击后切到 CTF 预览", "CTF" in str(label1), label1)
        body_ed = await evaluate("document.body.dataset.edition")
        check("body.edition 变为 ctf", body_ed == "ctf", body_ed)
        cap_disp = await evaluate("!!document.getElementById('bus-panel') || !!document.getElementById('capture-panel') || !!document.getElementById('console-input')")
        check("攻击终端已移除三舱、占领与旧命令控制台", cap_disp is False, cap_disp)
        form_disp = await evaluate("getComputedStyle(document.getElementById('ad-submit-btn')).display")
        check("攻击页保留 FLAG 提交按钮", form_disp != "none", form_disp)
        # 服务端形态不受影响
        health2 = json.loads(urllib.request.urlopen(BASE + "/api/health", timeout=5).read())
        check("前端预览不改服务端形态", health2.get("edition") == "range", health2.get("edition"))

        # 切回来
        await evaluate("document.getElementById('edition-badge').click()")
        await asyncio.sleep(0.4)
        label2 = await evaluate("document.getElementById('edition-badge').textContent")
        check("再次点击切回演练版", "演练" in str(label2), label2)

        # --- 2. 攻击页核心元素：3D 地球 + 卫星详情 + 剩余时间 + 非直连警告 + FLAG 提交 ---
        for eid in ("atk-globe-host", "contact-timer", "ct-remain", "ct-sub",
                    "atk-warn", "ak-node", "ak-state", "ak-elev", "ak-range",
                    "ad-name", "ad-flag", "ad-submit-btn"):
            exists = await evaluate(f"!!document.getElementById('{eid}')")
            check(f"攻击页元素存在 {eid}", exists is True, exists)
        check("3D 地球 canvas 已初始化", await evaluate("!!document.getElementById('globe')") is True)
        flag_ph = await evaluate("document.getElementById('ad-flag').placeholder")
        check("FLAG 输入框提示 SATCTF", "SATCTF" in str(flag_ph), flag_ph)

        # 从服务端拉源码，确认三视图同源与旧弹窗禁用
        src = urllib.request.urlopen(BASE + "/static/app.js?v=9o", timeout=5).read().decode("utf-8", "replace")
        check("同源状态接口 /api/has/nodes 已挂载", '"/api/has/nodes"' in src)
        check("三视图同源刷新函数已定义", "async function refreshHasNodes()" in src)
        check("攻击页相机跟随目标星", "camera.position.add(delta)" in src)
        check("靶场页印章与多跳感叹号已渲染", "hc-stamp" in src and "hc-relay-mark" in src)

        # --- 3. 链路告警弹窗：旧版断链模态框已停用，改为内联警告 ---
        alert_hidden = await evaluate("document.getElementById('link-alert').hidden")
        check("链路告警默认隐藏", alert_hidden is True, alert_hidden)
        for eid in ("link-alert-kicker", "link-alert-title", "link-alert-body",
                    "link-alert-meta", "btn-link-alert-ok"):
            exists = await evaluate(f"!!document.getElementById('{eid}')")
            check(f"告警弹窗元素存在 {eid}", exists is True, exists)
        check("旧断链弹窗已禁用", "不再弹旧版断链模态框" in src)
        check("攻击页内联警告由 HAS_NODES 驱动", "atk-warn" in src and "node.state" in src)

        # --- 4. 直连窗口倒计时：锁星后必须给出"还能打多久" ---
        def post_json(path, body):
            req = urllib.request.Request(
                BASE + path, data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.status, json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode() or "{}")

        code, reg = post_json("/api/register", {"name": "ui-cap-timer", "password": "demo1234"})
        if code == 409:
            code, reg = post_json("/api/login", {"name": "ui-cap-timer", "password": "demo1234"})
        token = reg.get("token")
        check("为倒计时检查建立队伍", bool(token), reg.get("name"))
        store = json.dumps({
            "id": reg.get("id"), "name": reg.get("name"), "token": token,
            "proxy_port": reg.get("proxy_port"),
            "active_challenge": reg.get("active_challenge"), "score": 0, "cmd": "",
        })
        await evaluate("localStorage.setItem('orbit-team', %s)" % json.dumps(store))

        g = json.loads(urllib.request.urlopen(BASE + "/api/contact?sat=G02", timeout=10).read())
        check("GEO 直连且无 LOS（恒定可见）",
              g.get("direct") is True and g.get("los_in_sec") is None, g)

        await send("Page.navigate", {"url": BASE + "/?sat=G02#attack"})
        for _ in range(20):
            await asyncio.sleep(0.8)
            if await evaluate("document.body.dataset.view") == "attack":
                break
        view = await evaluate("document.body.dataset.view")
        check("深链直达攻击台", view == "attack", view)
        check("攻击页复用同一台 3D 地球渲染器", await evaluate("!!document.querySelector('#atk-globe-host canvas')") is True)
        t_hidden = await evaluate("document.getElementById('contact-timer').hidden")
        check("锁定目标后显示直连窗口", t_hidden is False, t_hidden)
        t_text = await evaluate("document.getElementById('ct-remain').textContent")
        check("GEO 显示恒定可见", "恒定" in str(t_text), t_text)

        # LEO 过境窗口只有几分钟，等一颗绑定了真题的 LEO 进场再验（最多等 90 秒）
        leo = []
        for _ in range(30):
            hn = json.loads(urllib.request.urlopen(
                BASE + "/api/has/nodes?token=" + str(token), timeout=10).read())
            leo = [v["node"] for v in (hn.get("items") or {}).values()
                   if v.get("state") == "DIRECT" and v.get("orbit") == "leo"
                   and isinstance(v.get("los_in_sec"), (int, float))]
            if leo:
                break
            await asyncio.sleep(3)
        if leo:
            ct = json.loads(urllib.request.urlopen(
                BASE + f"/api/contact?sat={leo[0]}", timeout=10).read())
            check("LEO 直连返回 LOS 秒数",
                  isinstance(ct.get("los_in_sec"), (int, float)), ct)
            await send("Page.navigate", {"url": BASE + f"/?sat={leo[0]}#attack"})
            await asyncio.sleep(7)
            t2 = await evaluate("document.getElementById('ct-remain').textContent")
            check("LEO 倒计时为 T-xmXXs", "T-" in str(t2) and "m" in str(t2) and "s" in str(t2), t2)
            s2 = await evaluate("document.getElementById('ct-sub').textContent")
            check("LEO 显示直连剩余倒计时", "直连剩余" in str(s2), s2)
            toast2 = await evaluate("document.getElementById('toast').hidden")
            check("深链进攻击台不弹未锁定警告", toast2 is True, toast2)
        else:
            print("SKIP 此刻没有直连 LEO，过境倒计时跳过（换一个仿真时刻可复验）")

        # --- 4b. 网络攻防视图已退役（能力留给硬件端），后端 API 仍在线 ---
        net_tab = await evaluate("!!document.querySelector('.nav-tab[data-view=net]')")
        check("网络攻防 tab 已从虚拟端退役", net_tab is False, net_tab)
        check("旧 net 链接回落到作战视图", "if (name === \"net\" || name === \"rf\") name = \"bridge\";" in src)

        # API 三件套：拓扑 / shell / 遥测
        topo = json.loads(urllib.request.urlopen(BASE + "/api/net/topology", timeout=10).read())
        check("topology 编址 10.32.0.0/16", topo.get("network") == "10.32.0.0/16", topo.get("network"))
        check("topology 有节点和路由", len(topo.get("nodes", [])) > 10 and len(topo.get("routes", [])) > 10,
              (len(topo.get("nodes", [])), len(topo.get("routes", []))))
        hard = [r for r in topo.get("routes", []) if r.get("ip") == "10.32.1.53"]
        check("测控站为硬边界", len(hard) == 1 and hard[0]["status"] == "HARDENED", hard)
        check("未登录也有直连星路由", topo.get("tc", {}).get("direct", 0) > 0, topo.get("tc"))

        # shell：ping 测控站必须被拒（用户态命令真实走 API）
        _, sh_hard = post_json("/api/net/shell", {"token": token, "command": "ping 10.32.1.53"})
        check("shell ping 测控站被拒", "ttc_hardened" in "\n".join(sh_hard.get("lines", [])),
              sh_hard.get("lines"))

        # --- 4c. 无线对抗视图已退役（能力留给硬件端），RF/GNSS 后端 API 仍在线 ---
        check("无线对抗 tab 已从虚拟端退役",
              await evaluate("!!document.querySelector('.nav-tab[data-view=rf]')") is False)
        health_rf = json.loads(urllib.request.urlopen(BASE + "/api/health", timeout=5).read())
        check("health 暴露 rf 能力", (health_rf.get("rf") or {}).get("enabled") is True,
              health_rf.get("rf"))

        rf0 = json.loads(urllib.request.urlopen(BASE + "/api/rf/status", timeout=10).read())
        gnss0 = rf0.get("gnss") or {}
        check("GNSS 初始 LOCKED 且误差≈0",
              gnss0.get("state") == "LOCKED"
              and ((gnss0.get("error") or {}).get("total_m", 99) < 1.0),
              (gnss0.get("state"), gnss0.get("error")))
        check("GNSS 可见星 ≥4", (gnss0.get("visible_count") or 0) >= 4,
              gnss0.get("visible_count"))

        topo_rf = json.loads(urllib.request.urlopen(
            BASE + "/api/net/topology?token=" + str(token), timeout=10).read())
        direct_ips = {r["ip"] for r in topo_rf.get("routes", []) if r.get("status") == "DIRECT"}
        target_node = next((n for n in topo_rf.get("nodes", [])
                            if n.get("role") == "obc" and n.get("ip") in direct_ips), None)
        check("存在直连的 OBC 目标节点", target_node is not None,
              [n.get("id") for n in topo_rf.get("nodes", [])][:4])
        if target_node:
            sat_id, sat_ip = target_node["sat"], target_node["ip"]
            code, jam = post_json("/api/rf/jam", {
                "token": token, "action": "on", "band": "sband", "target": sat_id,
                "eirp_dbw": 80, "lat": 34.34, "lon": 108.94})
            assess = jam.get("assessment") or {}
            check("开启 S 波段干扰返回评估",
                  code == 200 and assess.get("suppressed") is True, assess)
            check("高 EIRP 压制目标星", sat_id in (jam.get("jammed_sats") or []),
                  jam.get("jammed_sats"))
            topo_j = json.loads(urllib.request.urlopen(
                BASE + "/api/net/topology?token=" + str(token), timeout=10).read())
            row_j = next((r for r in topo_j.get("routes", []) if r["ip"] == sat_ip), None)
            check("IP 路由显示 JAMMED", row_j is not None and row_j.get("status") == "JAMMED",
                  row_j)
            _, sh = post_json("/api/net/shell", {"token": token,
                                                 "command": f"ping {sat_ip}"})
            check("shell ping 被压制星返回 JAMMED",
                  "JAMMED" in "\n".join(sh.get("lines", [])), sh.get("lines"))

            code, jam_off = post_json("/api/rf/jam", {
                "token": token, "action": "off", "band": "sband"})
            check("关闭干扰接口返回成功", code == 200, jam_off)
            await asyncio.sleep(0.8)
            topo_back = json.loads(urllib.request.urlopen(
                BASE + "/api/net/topology?token=" + str(token), timeout=10).read())
            row_b = next((r for r in topo_back.get("routes", []) if r["ip"] == sat_ip), None)
            check("关闭干扰后路由恢复 DIRECT",
                  row_b is not None and row_b.get("status") == "DIRECT", row_b)

        # GNSS 星历欺骗：北向 0.5 km / 东向 -0.2 km
        code, sp = post_json("/api/rf/spoof", {
            "token": token, "action": "on", "north_km": 0.5, "east_km": -0.2})
        g_sp = sp.get("gnss") or {}
        err_sp = g_sp.get("error") or {}
        check("欺骗后 GNSS 判 SPOOFED", g_sp.get("state") == "SPOOFED", g_sp.get("state"))
        check("定位误差北向≈500m", abs(err_sp.get("north_m", 0) - 500) < 5, err_sp)
        check("定位误差东向≈-200m", abs(err_sp.get("east_m", 0) + 200) < 5, err_sp)

        # L1 干扰 → GNSS 失锁（压制优先于欺骗）
        code, jl = post_json("/api/rf/jam", {
            "token": token, "action": "on", "band": "l1", "eirp_dbw": 20,
            "lat": 34.3416, "lon": 108.9398})
        check("L1 干扰使 GNSS 失锁 JAMMED", (jl.get("gnss") or {}).get("state") == "JAMMED",
              (jl.get("gnss") or {}).get("state"))

        # 清理本队 RF 状态，避免影响后续刷新的拓扑断言
        post_json("/api/rf/reset", {"token": token})
        rf_clean = json.loads(urllib.request.urlopen(
            BASE + "/api/rf/status?token=" + str(token), timeout=10).read())
        check("reset 清空干扰与欺骗",
              (rf_clean.get("gnss") or {}).get("state") == "LOCKED"
              and not rf_clean.get("jammed_sats"),
              ((rf_clean.get("gnss") or {}).get("state"), rf_clean.get("jammed_sats")))

        # --- 5. 控制台无 JS 报错 ---
        errs = await evaluate("(window.__uierr||[]).length")
        check("无捕获到的 JS 异常", (errs or 0) == 0, errs)

        reader.cancel()
    print("\n==== UI VERIFY: %d PASS / %d FAIL ====" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
