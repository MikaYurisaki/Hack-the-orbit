# -*- coding: utf-8 -*-
"""离线回归：真题节点绑定（同星多题）、按题判分、判据与时间无关、攻破效果可见。

不需要启动服务；直接调用 app 模块的纯逻辑。
    .venv/Scripts/python.exe tests/has_logic_test.py
"""
from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import bus, config, effects, has, has_map  # noqa: E402

passed = failed = 0


def check(name: str, ok: bool, detail="") -> None:
    global passed, failed
    if ok:
        passed += 1
        print("PASS " + name)
    else:
        failed += 1
        print("FAIL " + name + ((" :: " + str(detail)) if detail else ""))


def main() -> None:
    # 1) 所有已部署题都有物理节点；2022 三题接到既有卫星（同星多题）
    check("节点映射 35 条（32 既有 + 3 道 HaaS 2022）", len(config.HAS_NODE_MAP) == 35,
          len(config.HAS_NODE_MAP))
    check("34 道已部署题全部绑定节点", set(has.DEPLOYED) <= set(config.HAS_NODE_MAP),
          sorted(set(has.DEPLOYED) - set(config.HAS_NODE_MAP)))
    check("black_hole -> G02（与 basic-service 同星）",
          config.HAS_NODE_MAP.get("black_hole") == "G02"
          and config.HAS_NODE_MAP.get("basic-service") == "G02")
    check("dijkstar -> G03（与 basic-handoff 同星）",
          config.HAS_NODE_MAP.get("dijkstar") == "G03"
          and config.HAS_NODE_MAP.get("basic-handoff") == "G03")
    check("sunfun -> L01-01（与 bus 同星）",
          config.HAS_NODE_MAP.get("sunfun") == "L01-01"
          and config.HAS_NODE_MAP.get("bus") == "L01-01")

    # 2) 同星多题：解题状态按 slug 独立判定，不会被节点级记录连带
    def fake_status(tid, token, slug):
        if slug == "basic-service":
            return {"opened": True, "solved": True}
        if slug == "black_hole":
            return {"opened": True, "solved": False}
        return {"opened": False, "solved": False}

    snap = has_map.build({}, 42, {}, {"G02"}, fake_status, "tok")
    items = snap["items"]
    check("同星多题：basic-service 已解", items["basic-service"]["solved"] is True
          and items["basic-service"]["state"] == "SOLVED")
    check("同星多题：black_hole 未被连带判已解", items["black_hole"]["solved"] is False
          and items["black_hole"]["state"] != "SOLVED", items["black_hole"]["state"])
    check("同星多题：已开题标记独立传递", items["black_hole"]["opened"] is True
          and items["basic-service"]["opened"] is True)
    check("2022 三题都在节点条目里",
          all(s in items for s in ("black_hole", "sunfun", "dijkstar")))

    # 3) 判据确定性：flag/seed 只由 (队伍, 题号) 派生，与时间/位置无关
    s1, s2 = has._seed_for(7, "sunfun"), has._seed_for(7, "sunfun")
    f1, f2 = has._flag_for("sunfun", s1), has._flag_for("sunfun", s2)
    check("同队同题 seed/flag 稳定", s1 == s2 and f1 == f2)
    check("不同队 flag 不同",
          has._flag_for("sunfun", has._seed_for(8, "sunfun")) != f1)

    # 4) 攻破效果：写 bias -> tick 后进入 TUMBLE 且链路明显降级（余量仍 > 0，不触发蓝军复位）
    r = effects.apply(77, "sunfun", "L01-01")
    check("攻破写入姿控偏置 4.0°", r and r["kind"] == "control" and r["bias_deg"] == 4.0, r)
    b = bus.REGISTRY.get(77, "L01-01")
    for _ in range(40):
        b.tick(0.5 * 3 * 0.25)
    s = effects.summary(77, "L01-01")
    check("姿态状态进入 TUMBLE", s["attitude_state"] == "TUMBLE", s["attitude_state"])
    check("链路降级且带宽压到 40% 以下", s["degraded"] and s["bandwidth_scale"] < 0.4,
          s["bandwidth_scale"])
    check("仍保留正向余量（蓝军只 WATCH，不自动复位）", s["link_margin_db"] > 0,
          s["link_margin_db"])
    check("指向误差与偏置量级一致", abs(s["pointing_error_deg"] - 4.0) < 0.5,
          s["pointing_error_deg"])
    r2 = effects.apply(77, "bus", "L01-01")
    check("同星第二题攻破不叠加偏置", r2 and r2["bias_deg"] == 4.0, r2)

    # 5) 附件显示名只写文件名；题面末尾无句号、不解释附件
    bad_labels = [(k, v["attach_label"]) for k, v in has.DEPLOYED.items()
                  if v["attach_name"] and v["attach_label"] != v["attach_name"]]
    check("附件显示名 == 纯文件名", not bad_labels, bad_labels[:3])

    js = (ROOT / "static" / "has2020.js").read_text(encoding="utf-8")
    descs = re.findall(r'desc:\s*"([^"]*)"', js)
    check("37 道题面都有 desc", len(descs) == 37, len(descs))
    check("题面末尾不带句号", all(not d.rstrip().endswith(("。", ".")) for d in descs),
          [d for d in descs if d.rstrip().endswith(("。", "."))][:3])
    check("题面不解释附件是什么", all(("附件是" not in d and "附件里" not in d
                                      and "下载 " not in d) for d in descs))

    print(f"==== HAS LOGIC: {passed} PASS / {failed} FAIL ====")
    raise SystemExit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
