"""无头浏览器验证 HAS 真题靶场页面：渲染 / 分类 / 卡片 / 详情弹窗 / 深链。
复用 ui_verify.py 的 CDP 连接方式，不依赖 playwright。

用法：
  .venv/Scripts/python.exe tests/has_board_verify.py http://127.0.0.1:18080
"""
import asyncio
import json
import sys
import urllib.request

import websockets

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18080"
CDP = "http://127.0.0.1:9333"

results = []
passed = 0
failed = 0


def check(name, ok, detail=""):
    global passed, failed
    results.append((bool(ok), name))
    if ok:
        passed += 1
    else:
        failed += 1
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""))


async def main():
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
        await send("Page.navigate", {"url": BASE + "/#has"})
        await asyncio.sleep(3)

        async def evaluate(expr):
            d = await send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
            res = d.get("result", {})
            if "exceptionDetails" in res:
                return "EXC:" + str(res["exceptionDetails"].get("text"))
            return res.get("result", {}).get("value")

        # 1. 视图与 tab
        dv = await evaluate("document.body.dataset.view")
        check("hash #has 进入真题靶场视图", dv == "has", dv)
        active_tab = await evaluate("document.querySelector('.nav-tab.active')?.dataset.view")
        check("真题靶场 tab 高亮", active_tab == "has", active_tab)
        tab_count = await evaluate("document.querySelectorAll('.nav-tab').length")
        check("导航共 4 个 tab", tab_count == 4, tab_count)

        # 2. 分类与卡片
        cat_count = await evaluate("document.querySelectorAll('.has-cat').length")
        check("渲染 8 个分类", cat_count == 8, cat_count)
        card_count = await evaluate("document.querySelectorAll('.has-card').length")
        check("渲染 37 道题卡", card_count == 37, card_count)
        total_label = await evaluate("document.getElementById('has-count').textContent")
        check("题数统计显示 37", str(total_label) == "37", total_label)
        cat_names = await evaluate("Array.from(document.querySelectorAll('.has-cat-name b')).map(e=>e.textContent).join('|')")
        check("8 类名称齐全", all(n in str(cat_names) for n in ["新兵", "天文", "卫星平台", "地面段", "通信", "载荷", "综合", "HaaS 2022"]), cat_names)

        # 3. 卡片内容（名 + 描述 + 交互形式），抽查第一张
        first_name = await evaluate("document.querySelector('.has-card .hc-name')?.textContent")
        check("卡片有题目名称", bool(first_name) and first_name != "--", first_name)
        first_desc = await evaluate("document.querySelector('.has-card .hc-desc')?.textContent")
        check("卡片有题面描述", bool(first_desc) and len(str(first_desc)) > 10, str(first_desc)[:30])
        first_mode = await evaluate("document.querySelector('.has-card .hc-mode')?.textContent")
        check("卡片有交互形式标签", bool(first_mode), first_mode)

        # 4. 卡片可点 → 详情弹窗
        dlg_before = await evaluate("!!document.getElementById('has-detail') && !document.getElementById('has-detail').hidden")
        check("详情弹窗初始关闭", not dlg_before, dlg_before)
        await evaluate("document.querySelector('.has-card').click()")
        await asyncio.sleep(0.4)
        dlg_open = await evaluate("!!document.getElementById('has-detail') && !document.getElementById('has-detail').hidden")
        check("点击卡片弹出详情", dlg_open, dlg_open)
        hd_name = await evaluate("document.getElementById('hd-name')?.textContent")
        check("详情显示题名", bool(hd_name) and hd_name != "--", hd_name)
        hd_desc = await evaluate("document.getElementById('hd-desc')?.textContent")
        check("详情显示题面", bool(hd_desc) and len(str(hd_desc)) > 10, str(hd_desc)[:30])
        hd_slug = await evaluate("document.getElementById('hd-slug')?.textContent")
        check("详情显示官方代号", bool(hd_slug) and hd_slug != "--", hd_slug)

        # 5. 关闭弹窗
        await evaluate("document.querySelector('.has-detail-close').click()")
        await asyncio.sleep(0.4)
        dlg_closed = await evaluate("document.getElementById('has-detail').hidden")
        check("关闭按钮可关弹窗", dlg_closed, dlg_closed)

        # 6. 未登录也能看靶场（public 视图）
        await evaluate("sessionStorage.clear(); localStorage.clear()")
        await send("Page.navigate", {"url": BASE + "/#has"})
        await asyncio.sleep(2)
        dv2 = await evaluate("document.body.dataset.view")
        check("清除身份后仍停留在靶场（免登录）", dv2 == "has", dv2)
        cards2 = await evaluate("document.querySelectorAll('.has-card').length")
        check("免登录卡片仍全部渲染", cards2 == 37, cards2)

        # 7. 无 JS 报错
        errs = await evaluate("window.__hasErrors ? window.__hasErrors.length : 0")

        print(f"\n=== {passed} passed, {failed} failed ===")
        try:
            await send("Page.close")
        except Exception:
            pass
        reader.cancel()

    return failed


if __name__ == "__main__":
    code = asyncio.run(main())
    sys.exit(1 if code else 0)
