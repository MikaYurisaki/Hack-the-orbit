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
        check("静态资源为 v=8j", "v=8j" in str(ver), ver)

        # --- 1. 形态徽标可点 + 预览切换 ---
        badge_tag = await evaluate("document.getElementById('edition-badge').tagName")
        check("形态徽标是 button", badge_tag == "BUTTON", badge_tag)
        label0 = await evaluate("document.getElementById('edition-badge').textContent")
        check("初始标签为演练专业版", "演练" in str(label0), label0)
        hidden0 = await evaluate("getComputedStyle(document.querySelector('.submit-row')).display")
        check("演练版隐藏 flag 提交框", hidden0 == "none", hidden0)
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
        src = urllib.request.urlopen(BASE + "/static/app.js?v=8j", timeout=5).read().decode("utf-8", "replace")
        check("链路告警函数已定义", "function checkLinkAlert(view)" in src)
        check("告警挂进 updateLinkUI", "checkLinkAlert(view);" in src)
        check("含卫星不可达分支", "卫星已离开通信范围" in src)
        check("含星间中继分支", "直连不可达，正在经星间链路传输" in src)
        check("告警已做去重", "lastLinkEventKey" in src)

        # --- 4. 控制台无 JS 报错 ---
        errs = await evaluate("(window.__uierr||[]).length")
        check("无捕获到的 JS 异常", (errs or 0) == 0, errs)

        reader.cancel()
    print("\n==== UI VERIFY: %d PASS / %d FAIL ====" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
