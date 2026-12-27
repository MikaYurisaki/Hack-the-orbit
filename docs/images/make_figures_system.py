"""生成可研报告用「平台软件总体架构图」与「靶标资源管理流程图」。

纯结构图：大标题下不写解释，图内只保留层次名称与连接关系。
中文全部为 SVG 矢量文本，本地渲染。

Run: python docs/images/make_figures_system.py
Then render *.html to PNG with headless Edge.
"""
from make_figures import (PALETTE, arrow, rect, txt, wrap)


def chip(x, y, w, h, label, name, size=17):
    color, fill = PALETTE[name]
    return rect(x, y, w, h, fill, color, rx=9, sw=1.6) + txt(
        x + w / 2, y + h / 2, label, "cp", "middle", color, size=size)


def band(x, y, w, h, label, name):
    color, fill = PALETTE[name]
    return (rect(x, y, w, h, fill, color, rx=10, sw=1.2, dash="6 4")
            + txt(x + 16, y + h / 2, label, "bt", fill=color, size=17))


def fig_software_arch():
    w, h = 1200, 880
    p = [rect(40, 28, 8, 34, PALETTE["blue"][0], PALETTE["blue"][0], rx=4, sw=0)
         + txt(60, 46, "平台软件总体架构", "t", size=28)]

    # 主服务进程边界（第二、三层）
    p.append(rect(196, 176, 964, 294, "#ffffff", PALETTE["teal"][0], rx=12, sw=1.6, dash="7 5"))
    p.append(txt(1150, 204, "space-range.service 单进程", "sm", "end", PALETTE["teal"][0], size=12))

    rows = [
        (100, "前端展示层", "blue",
         ["Three.js 三维态势", "Canvas 2D 拓扑", "选手攻击终端", "教师管理界面"]),
        (210, "后台业务层", "teal",
         ["用户与队伍管理", "题库与节点映射", "判分与状态管理", "靶标调度与事件"]),
        (388, "轨道仿真层", "purple",
         ["轨道计算引擎", "拓扑与可达性", "链路在环代理", "姿态与攻击效果"]),
        (562, "靶标执行层", "amber",
         ["HaaS 真题桥接", "内置协议引擎", "sat-os 容器池", "真实主机靶机"]),
        (728, "基础设施层", "gray",
         ["Linux + systemd", "Python + FastAPI", "SQLite WAL", "Docker"]),
    ]
    XS = [216, 452, 688, 924]
    for y, label, name, cards in rows:
        p.append(band(40, y, 140, 62, label, name))
        for x, text in zip(XS, cards):
            p.append(chip(x, y, 216, 62, text, name, size=16))

    links = [
        (162, 210, "HTTP · WebSocket · TCP", "blue"),
        (272, 388, "进程内调用", "teal"),
        (450, 562, "TCP 代理 · 容器网络", "purple"),
        (624, 728, "容器与存储", "amber"),
    ]
    for y1, y2, label, name in links:
        p.append(arrow(600, y1, 600, y2, name, sw=2.2))
        color, _ = PALETTE[name]
        p.append(txt(618, (y1 + y2) / 2, label, "sm", fill=color, size=13))

    wrap(p, w, h, "fig1_software_arch.svg")


def fig_target_lifecycle():
    w, h = 1000, 880
    p = [rect(40, 28, 8, 34, PALETTE["blue"][0], PALETTE["blue"][0], rx=4, sw=0)
         + txt(60, 46, "靶标资源管理流程", "t", size=28)]

    steps = [
        (100, 72, "题库管理（新增 / 修改 / 删除）", "blue", 360),
        (218, 72, "题目配置与节点映射", "teal", 260),
        (390, 120, "容器调度", "purple", 0),
        (590, 72, "Docker 容器运行环境", "amber", 280),
        (708, 72, "服务运行与判分反馈", "teal", 260),
    ]
    for y, hh, label, name, ww in steps:
        if label == "容器调度":
            p.append(rect(140, y, 720, hh, PALETTE["purple"][1], PALETTE["purple"][0], rx=10, sw=1.6))
            p.append(txt(500, y + 22, label, "bt", "middle", PALETTE["purple"][0], size=17))
            for x, op, nm in [(180, "创建", "teal"), (420, "修改", "blue"), (660, "删除", "coral")]:
                p.append(chip(x, y + 44, 160, 56, op, nm, size=16))
        else:
            p.append(chip(500 - ww / 2, y, ww, hh, label, name, size=17))

    for y1, y2 in [(172, 218), (290, 390), (510, 590), (662, 708)]:
        p.append(arrow(500, y1, 500, y2, "blue", sw=2.2))

    p.append(chip(140, 806, 320, 42, "增题不改轨道 / 拓扑 / 前端", "gray", size=14))
    p.append(chip(540, 806, 320, 42, "增题 ≠ 增星", "coral", size=14))

    wrap(p, w, h, "fig2_target_lifecycle.svg")


if __name__ == "__main__":
    fig_software_arch()
    fig_target_lifecycle()
    print("generated fig1_software_arch.svg / .html and fig2_target_lifecycle.svg / .html")
