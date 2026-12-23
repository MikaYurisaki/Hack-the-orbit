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
        check("静态资源为 v=9h", "v=9h" in str(ver), ver)

        # --- 1. 形态徽标可点 + 预览切换 ---
        badge_tag = await evaluate("document.getElementById('edition-badge').tagName")
        check("形态徽标是 button", badge_tag == "BUTTON", badge_tag)
        label0 = await evaluate("document.getElementById('edition-badge').textContent")
        check("初始标签为演练专业版", "演练" in str(label0), label0)
        hidden0 = await evaluate("getComputedStyle(document.querySelector('.submit-row')).display")
        check("演练版也显示 flag 提交框（不因形态隐藏）", hidden0 != "none", hidden0)
        console0 = await evaluate("getComputedStyle(document.getElementById('console-input-row')).display")
        check("演练版显示 CONSOLE 命令输入", console0 != "none", console0)

        # 点击徽标切到 CTF 预览
        await evaluate("document.getElementById('edition-badge').click()")
        await asyncio.sleep(0.5)
        label1 = await evaluate("document.getElementById('edition-badge').textContent")
        check("点击后切到 CTF 预览", "CTF" in str(label1), label1)
        body_ed = await evaluate("document.body.dataset.edition")
        check("body.edition 变为 ctf", body_ed == "ctf", body_ed)
        cap_disp = await evaluate("getComputedStyle(document.getElementById('capture-panel')).display")
        check("CTF 预览隐藏占领面板", cap_disp == "none", cap_disp)
        form_disp = await evaluate("getComputedStyle(document.querySelector('.submit-row')).display")
        check("CTF 预览恢复 flag 提交框", form_disp != "none", form_disp)
        srv = await evaluate("JSON.stringify({ds:document.body.dataset.edition})")
        # 服务端形态不受影响
        health2 = json.loads(urllib.request.urlopen(BASE + "/api/health", timeout=5).read())
        check("前端预览不改服务端形态", health2.get("edition") == "range", health2.get("edition"))

        # 切回来
        await evaluate("document.getElementById('edition-badge').click()")
        await asyncio.sleep(0.4)
        label2 = await evaluate("document.getElementById('edition-badge').textContent")
        check("再次点击切回演练版", "演练" in str(label2), label2)

        # --- 2. CONSOLE 命令入口：用真实交互，不靠全局函数（app.js 是 ES module）---
        placeholder = await evaluate("document.getElementById('console-input').placeholder")
        check("命令输入框提示 CRED", "CRED" in str(placeholder), placeholder)
        log0 = await evaluate("document.getElementById('log').children.length")
        await evaluate("document.getElementById('console-input').value='CRED SATCTF{test}'")
        await evaluate("document.getElementById('btn-console-send').click()")
        await asyncio.sleep(0.4)
        log1 = await evaluate("document.getElementById('log').children.length")
        check("CONSOLE 命令执行有回执", log1 > log0, f"log {log0}->{log1}")
        all_log = await evaluate("document.getElementById('log').textContent")
        check("命令回显含 CRED", "ORBIT> CRED SATCTF{test}" in str(all_log), all_log[-120:])
        cleared = await evaluate("document.getElementById('console-input').value")
        check("命令执行后输入框清空", cleared == "", cleared)

        # --- 3. 链路告警弹窗：DOM 完整性 + 源码挂载点（ES module 函数不暴露全局）---
        alert_hidden = await evaluate("document.getElementById('link-alert').hidden")
        check("链路告警默认隐藏", alert_hidden is True, alert_hidden)
        for eid in ("link-alert-kicker", "link-alert-title", "link-alert-body",
                    "link-alert-meta", "btn-link-alert-ok"):
            exists = await evaluate(f"!!document.getElementById('{eid}')")
            check(f"告警弹窗元素存在 {eid}", exists is True, exists)
        # 从服务端拉源码，确认 checkLinkAlert 已挂进 updateLinkUI 且两种分支都在
        src = urllib.request.urlopen(BASE + "/static/app.js?v=9h", timeout=5).read().decode("utf-8", "replace")
        check("链路告警函数已定义", "function checkLinkAlert(view)" in src)
        check("告警挂进 updateLinkUI", "checkLinkAlert(view);" in src)
        check("含卫星不可达分支", "卫星已离开通信范围" in src)
        check("含星间中继分支", "直连不可达，正在经星间链路传输" in src)
        check("告警已做去重", "lastLinkEventKey" in src)

        # --- 3a. 中继星不可攻击：选中后按钮变灰并给出明确原因，不再报 unknown challenge ---
        check("中继星识别函数已定义", "function isMissionTarget(slug)" in src)
        check("中继星按钮禁用文案", "纯中继 · 无载荷" in src)
        check("攻击终端入口按钮文案", "进入攻击终端" in src)

        # --- 3b. 三舱协同显性化：带宽/丢包格子 + 续活链回执 ---
        for eid in ("bus-bw", "bus-loss"):
            exists = await evaluate(f"!!document.getElementById('{eid}')")
            check(f"三舱面板存在 {eid}", exists is True, exists)
        check("三舱面板渲染续活链", "module.chain || {}" in src)
        check("三舱面板渲染链路回执", "module.uplink_note" in src)
        check("协同分只结算一次由服务端判定", "STAGE_POINTS" not in src)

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
        await asyncio.sleep(7)
        view = await evaluate("document.body.dataset.view")
        check("深链直达攻击台", view == "attack", view)
        t_hidden = await evaluate("document.getElementById('contact-timer').hidden")
        check("锁定目标后显示直连窗口", t_hidden is False, t_hidden)
        t_text = await evaluate("document.getElementById('ct-remain').textContent")
        check("GEO 显示恒定可见", "恒定" in str(t_text), t_text)

        # LEO 过境窗口只有几分钟，等一颗进场再验（最多等 90 秒）
        leo = []
        for _ in range(30):
            uni = json.loads(urllib.request.urlopen(BASE + "/api/universe", timeout=10).read())
            leo = [n["id"] for n in uni["nodes"] if n["orbit"] == "leo" and n["direct"]]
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
            check("LEO 倒计时为 mm:ss", ":" in str(t2), t2)
            s2 = await evaluate("document.getElementById('ct-sub').textContent")
            check("LEO 提示后失去直连", "失去直连" in str(s2), s2)
            toast2 = await evaluate("document.getElementById('toast').hidden")
            check("深链进攻击台不弹未锁定警告", toast2 is True, toast2)
        else:
            print("SKIP 此刻没有直连 LEO，过境倒计时跳过（换一个仿真时刻可复验）")

        # --- 4b. 网络攻防视图：IP 路由表 + shell + 测控硬边界 + 遥测 ---
        net_tab = await evaluate("!!document.querySelector('.nav-tab[data-view=net]')")
        check("存在网络攻防 tab", net_tab is True, net_tab)
        view_net = await evaluate("!!document.getElementById('view-net')")
        check("存在网络攻防视图", view_net is True, view_net)

        # API 三件套：拓扑 / shell / 遥测
        topo = json.loads(urllib.request.urlopen(BASE + "/api/net/topology", timeout=10).read())
        check("topology 编址 10.32.0.0/16", topo.get("network") == "10.32.0.0/16", topo.get("network"))
        check("topology 有节点和路由", len(topo.get("nodes", [])) > 10 and len(topo.get("routes", [])) > 10,
              (len(topo.get("nodes", [])), len(topo.get("routes", []))))
        hard = [r for r in topo.get("routes", []) if r.get("ip") == "10.32.1.53"]
        check("测控站为硬边界", len(hard) == 1 and hard[0]["status"] == "HARDENED", hard)
        check("未登录也有直连星路由", topo.get("tc", {}).get("direct", 0) > 0, topo.get("tc"))

        # 切到 net 视图，DOM 应渲染出路由表
        await evaluate("document.querySelector('.nav-tab[data-view=net]').click()")
        await asyncio.sleep(1.0)
        body_view = await evaluate("document.body.dataset.view")
        check("切换到 net 视图", body_view == "net", body_view)
        row_count = await evaluate("document.getElementById('net-routes').children.length")
        check("路由表渲染出行", (row_count or 0) > 10, row_count)
        hard_cell = await evaluate("document.getElementById('net-routes').textContent")
        check("路由表显示硬边界", "硬边界" in str(hard_cell), "")

        # shell：ping 测控站必须被拒（用户态命令真实走 API）
        await evaluate("document.getElementById('net-input').value='ping 10.32.1.53'")
        await evaluate("document.getElementById('btn-net-send').click()")
        await asyncio.sleep(0.8)
        net_log = await evaluate("document.getElementById('net-log').textContent")
        check("shell ping 测控站被拒", "ttc_hardened" in str(net_log), str(net_log)[-160:])

        # 遥测只读帧
        tm = await evaluate("document.getElementById('net-tm-frame').textContent")
        check("遥测帧渲染 SYNC/APID", "SYNC" in str(tm) and "APID" in str(tm), str(tm)[:100])
        check("遥测标注 READ_ONLY", "READ_ONLY" in str(tm), str(tm)[-80:])

        # --- 4c. 无线对抗：干扰机链路预算 + 压制断链 + GNSS 星历欺骗 ---
        check("存在无线对抗 tab",
              await evaluate("!!document.querySelector('.nav-tab[data-view=rf]')") is True)
        check("存在无线对抗视图",
              await evaluate("!!document.getElementById('view-rf')") is True)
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

            await evaluate("document.querySelector('.nav-tab[data-view=rf]').click()")
            await asyncio.sleep(1.2)
            check("切换到 rf 视图",
                  await evaluate("document.body.dataset.view") == "rf")
            rf_dom = await evaluate("document.getElementById('rf-js').textContent")
            check("RF 面板显示 J/S 数值", "dB" in str(rf_dom), rf_dom)
            read_dom = await evaluate("document.getElementById('rf-jam-readout').textContent")
            check("干扰机回执含压制判定", "压制成功" in str(read_dom), str(read_dom)[:160])
            await evaluate("document.getElementById('btn-rf-jam-off').click()")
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
        # 前端 4s 轮询一次 RF 态势，等一轮再断言 DOM
        await asyncio.sleep(4.5)
        g_dom = await evaluate("document.getElementById('rf-gnss-state').textContent")
        check("前端显示 SPOOFED", str(g_dom) == "SPOOFED", g_dom)
        read_gnss = await evaluate("document.getElementById('rf-gnss-readout').textContent")
        check("前端显示定位误差 ≈538.5 m",
              "定位误差" in str(read_gnss) and "538.5" in str(read_gnss),
              str(read_gnss)[:160])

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
