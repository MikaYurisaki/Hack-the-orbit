"""无头浏览器验证 HAS 真题靶场做题区（走真实注册流程）。

验证：可做题标记 / 开题 / 连接信息 / 附件 / flag 提交回执。
用法：.venv/Scripts/python.exe tests/has_play_verify.py http://127.0.0.1:18080
"""
import asyncio, json, sys, time, urllib.request
import websockets

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18080"
CDP = "http://127.0.0.1:9333"
passed = failed = 0

def check(name, ok, detail=""):
    global passed, failed
    if ok: passed += 1
    else: failed += 1
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""))

async def main():
    req = urllib.request.Request(CDP + "/json/new?" + BASE + "/", data=b"{}", method="PUT")
    tab = json.load(urllib.request.urlopen(req, timeout=5))
    seq = 0; pending = {}
    async with websockets.connect(tab["webSocketDebuggerUrl"], max_size=None) as ws:
        async def send(m, p=None, t=10):
            nonlocal seq
            seq += 1; mid = seq
            await ws.send(json.dumps({"id": mid, "method": m, "params": p or {}}))
            fut = asyncio.get_event_loop().create_future(); pending[mid] = fut
            return await asyncio.wait_for(fut, t)
        async def recv():
            async for msg in ws:
                d = json.loads(msg)
                if d.get("id") in pending and not pending[d["id"]].done():
                    pending[d["id"]].set_result(d)
        r = asyncio.create_task(recv())
        await send("Network.enable"); await send("Network.setCacheDisabled", {"cacheDisabled": True})
        await send("Page.enable"); await send("Runtime.enable")
        await send("Page.navigate", {"url": BASE + "/"})
        await asyncio.sleep(3)
        async def ev(expr):
            d = await send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
            res = d.get("result", {})
            if "exceptionDetails" in res:
                return "EXC:" + str(res["exceptionDetails"].get("text"))
            return res.get("result", {}).get("value")

        check("版本 v=8z", "v=8z" in str(await ev("document.querySelector('script[type=module]').src")))
        # 真实注册
        name = "hasui" + time.strftime("%H%M%S")
        await ev("document.getElementById('team-name').value='%s';document.getElementById('team-pass').value='test1234';document.getElementById('btn-register').click()" % name)
        await asyncio.sleep(2)
        # 进靶场
        await ev("document.querySelector('.nav-tab[data-view=has]').click()")
        await asyncio.sleep(1)
        check("进入真题靶场", await ev("document.body.dataset.view") == "has")
        check("可做题卡片 1 道", await ev("document.querySelectorAll('.hc-deploy.ready').length") == 1)
        check("待部署卡片 33 道", await ev("document.querySelectorAll('.hc-deploy.pending').length") == 33)
        await ev("document.querySelectorAll('.has-card').forEach(b=>{if(b.querySelector('.hc-slug')?.textContent==='antenna')b.click()})")
        await asyncio.sleep(2)
        check("详情弹窗打开", await ev("!document.getElementById('has-detail').hidden"))
        check("做题区可见", await ev("!document.getElementById('hd-play').hidden"))
        check("待部署提示隐藏", await ev("document.getElementById('hd-pending').hidden"))
        check("连接命令已填", "nc " in str(await ev("document.getElementById('hd-connect').textContent")))
        check("首行 TEAM 已填", "TEAM " in str(await ev("document.getElementById('hd-firstline').textContent")))
        check("附件链接已填", "/api/has/attachment" in str(await ev("document.getElementById('hd-attach').href")))
        await ev("document.getElementById('hd-flag').value='SATCTF{wrong}';document.getElementById('hd-submit-btn').click()")
        await asyncio.sleep(1)
        check("错误 flag 有回执", "不正确" in str(await ev("document.getElementById('hd-verify').textContent")))
        check("提交按钮可点", await ev("document.getElementById('hd-submit-btn').tagName") == "BUTTON")

        try: await send("Page.close")
        except Exception: pass
        r.cancel()
    print(f"\n=== {passed} passed, {failed} failed ===")
    return failed

if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
