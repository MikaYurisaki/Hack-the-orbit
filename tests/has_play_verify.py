"""无头浏览器验证 HAS 真题靶场做题区（走真实注册流程，且与节点实时状态同步）。

验证：节点状态印章 / 不可达拦截 / 直连题开题 / 连接信息 / 附件 / flag 提交回执。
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
        async def click_slug(slug):
            await ev("document.querySelectorAll('.has-card').forEach(b=>{if(b.dataset.slug==='%s')b.click()})" % slug)
            await asyncio.sleep(2)
        async def close_modal():
            await ev("document.querySelector('.has-detail-close').click()")
            await asyncio.sleep(0.4)

        check("版本 v=9q", "v=9q" in str(await ev("document.querySelector('script[type=module]').src")))
        # 真实注册
        name = "hasui" + time.strftime("%H%M%S")
        await ev("document.getElementById('team-name').value='%s';document.getElementById('team-pass').value='test1234';document.getElementById('btn-register').click()" % name)
        await asyncio.sleep(2)
        # 进靶场
        await ev("document.querySelector('.nav-tab[data-view=has]').click()")
        await asyncio.sleep(1.5)
        check("进入真题靶场", await ev("document.body.dataset.view") == "has")
        check("可做题卡片 34 道", await ev("document.querySelectorAll('.hc-deploy.ready').length") == 34)
        check("待部署卡片 3 道", await ev("document.querySelectorAll('.hc-deploy.pending').length") == 3)
        check("无'独立题'例外（2022 三题已接到卫星节点）",
              await ev("document.querySelectorAll('.has-card[data-kind=independent]').length") == 0)
        check("HaaS 2022 三题绑定的卫星节点正确", await ev("""(() => {
          const want = { black_hole: 'G02', dijkstar: 'G03', sunfun: 'L01-01' };
          return Object.entries(want).every(([slug, node]) => {
            const c = document.querySelector(`.has-card[data-slug="${slug}"]`);
            if (!c) return false;
            const badge = c.querySelector('.hc-node-id');
            return c.dataset.kind === 'satellite' && badge && badge.textContent === node;
          });
        })()"""))
        check("节点状态已同步到卡片", await ev("document.querySelectorAll('.has-card:not([data-state=OUT])').length") > 0)
        check("GEO 新手题恒定直连", await ev("document.querySelector('.has-card[data-slug=basic-file]').dataset.state") == "DIRECT")

        # 不可达卫星：卡片灰化盖章，点击只弹警告，不打开详情/做题区
        out_slug = await ev("""(() => {
          const c = [...document.querySelectorAll('.has-card[data-state=OUT][data-kind=satellite]')]
            .find(x => x.querySelector('.hc-deploy.ready') && x.querySelector('.hc-mode')?.textContent.includes('命令行'));
          return c ? c.dataset.slug : null;
        })()""")
        check("存在不可达已部署卫星题", bool(out_slug), out_slug)
        if out_slug:
            check("不可达卡片显示印章", await ev("document.querySelector('.has-card[data-slug=%s] .hc-stamp')?.textContent.includes('不在通信范围')" % out_slug))
            await click_slug(out_slug)
            check("点击不可达卡片不打开详情", await ev("document.getElementById('has-detail') === null || document.getElementById('has-detail').hidden") is True)
            check("点击不可达卡片给出回执", "不在通信范围" in str(await ev("document.getElementById('toast').textContent")))

        # 地面站题：直达可访问，不灰化不盖章，有高塔标识，点击可进入
        gs_info = await ev("""(() => {
          const cards = [...document.querySelectorAll('.has-card[data-kind=ground_station]')];
          const ready = cards.filter(c => c.querySelector('.hc-deploy.ready'));
          const bad = cards.filter(c => c.dataset.state === 'OUT' || c.dataset.state === 'DIRECT' && false);
          const tower = cards.filter(c => getComputedStyle(c.querySelector('.hc-tower')).display !== 'none');
          const c0 = ready[0];
          return {
            count: cards.length, ready: ready.length, tower: tower.length,
            states: cards.map(c => c.dataset.state),
            stampShown: cards.filter(c => { const s = c.querySelector('.hc-stamp'); return s && getComputedStyle(s).display !== 'none'; }).length,
            slug: c0 ? c0.dataset.slug : null,
          };
        })()""")
        check("地面站卡片共 5 张", gs_info and gs_info["count"] == 5, gs_info)
        check("地面站无不可达状态", gs_info and all(s in ("DIRECT", "SOLVED") for s in gs_info["states"]), gs_info)
        check("地面站不显示不可达印章", gs_info and gs_info["stampShown"] == 0, gs_info)
        check("地面站显示高塔标识", gs_info and gs_info["tower"] == 5, gs_info)
        if gs_info and gs_info["slug"]:
            await click_slug(gs_info["slug"])
            check("点击地面站卡片打开做题详情", await ev("!document.getElementById('has-detail').hidden"))
            check("地面站题可直接开题", "已开题" in str(await ev("document.getElementById('hd-verify').textContent")))
            await close_modal()

        # 直连且 nc+附件 的卫星题：连接命令 / 首行 / 附件 / 错误 flag 回执
        live_slug = await ev("""(() => {
          const c = [...document.querySelectorAll('.has-card[data-state=DIRECT][data-kind=satellite]')]
            .find(x => x.querySelector('.hc-deploy.ready') && x.querySelector('.hc-mode')?.textContent.includes('命令行 + 附件'));
          return c ? c.dataset.slug : null;
        })()""")
        check("存在直连 nc+附件 题", bool(live_slug), live_slug)
        if live_slug:
            await click_slug(live_slug)
            check("详情弹窗打开", await ev("!document.getElementById('has-detail').hidden"))
            check("做题区可见", await ev("!document.getElementById('hd-play').hidden"))
            check("待部署提示隐藏", await ev("document.getElementById('hd-pending').hidden"))
            check("连接命令已填", "nc " in str(await ev("document.getElementById('hd-connect').textContent")))
            check("首行 TEAM 已填", "TEAM " in str(await ev("document.getElementById('hd-firstline').textContent")))
            check("附件链接已填", "/api/has/attachment" in str(await ev("document.getElementById('hd-attach').href")))
            check("开题回执", "已开题" in str(await ev("document.getElementById('hd-verify').textContent")))
            await ev("document.getElementById('hd-flag').value='SATCTF{wrong}';document.getElementById('hd-submit-btn').click()")
            await asyncio.sleep(1)
            check("错误 flag 有回执", "不正确" in str(await ev("document.getElementById('hd-verify').textContent")))
            check("提交按钮可点", await ev("document.getElementById('hd-submit-btn').tagName") == "BUTTON")
            await close_modal()

        # 关闭弹窗后页面必须恢复可点（回归：CSS display 盖掉 [hidden] 导致透明遮罩拦截点击）
        check("关闭后弹窗真正隐藏", await ev("document.getElementById('has-detail').hidden"))
        hit = await ev("(() => { const el = document.elementFromPoint(innerWidth/2, innerHeight/2); return el ? (el.closest('#has-detail') ? 'modal' : el.tagName) : 'none'; })()")
        check("关闭后页面不再被遮罩挡住", hit != "modal", hit)
        await click_slug("basic-file")
        check("关闭后能再次点开其他题", await ev("!document.getElementById('has-detail').hidden && document.getElementById('hd-name').textContent.includes('Data')"))
        check("basic-file 走附件形态（无 nc 行）", await ev("document.getElementById('hd-step-connect').hidden && document.getElementById('hd-step-first').hidden"))
        attach_href = ""
        for _ in range(10):
            attach_href = str(await ev("document.getElementById('hd-attach').href"))
            if "slug=basic-file" in attach_href:
                break
            await asyncio.sleep(0.5)
        check("basic-file 附件已填", "slug=basic-file" in attach_href, attach_href)
        await close_modal()

        # 多跳题存在黄色感叹号（若当前没有 RELAY 状态则跳过，不误报）
        relay_count = await ev("""(() => {
          const cards = [...document.querySelectorAll('.has-card[data-state=RELAY]')];
          return cards.filter(c => getComputedStyle(c.querySelector('.hc-relay-mark')).display !== 'none').length;
        })()""")
        check("多跳题黄色感叹号与状态同步", relay_count == await ev("document.querySelectorAll('.has-card[data-state=RELAY]').length"), relay_count)

        # 本轮已上线 rbs_m2 / apollo_gcm / monroe / nena 四题；仍待部署的 3 题不出现做题区矛盾
        check("待部署卡片 3 道", await ev("document.querySelectorAll('.hc-deploy.pending').length") == 3)
        await click_slug("spacedb")
        await asyncio.sleep(0.6)
        check("待部署题显示待部署且隐藏做题区", await ev("!document.getElementById('hd-pending').hidden && document.getElementById('hd-play').hidden"))
        check("待部署提示列出已上线题目", "Track the Sat" in str(await ev("document.getElementById('hd-deployed-list').textContent")))
        await close_modal()
        await click_slug("monroe")
        await asyncio.sleep(0.6)
        check("原待部署题 monroe 已可做题", await ev("document.getElementById('hd-pending').hidden && !document.getElementById('hd-play').hidden"))
        check("monroe 连接/附件区可见", "17235" in str(await ev("document.getElementById('hd-connect').textContent")) and "/api/has/attachment" in str(await ev("document.getElementById('hd-attach').href")))
        await close_modal()

        try: await send("Page.close")
        except Exception: pass
        r.cancel()
    print(f"\n=== {passed} passed, {failed} failed ===")
    return failed

if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
