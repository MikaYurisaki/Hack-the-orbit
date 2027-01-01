"""题目自主接入与合规审核模块回归。

    python tests/hub_test.py [BASE_URL]

离线部分直接校验静态检查与审核流；在线部分在 BASE_URL 可达时跑端到端接口。
"""

from __future__ import annotations

import base64
import io
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from app import challenge_hub  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else ""
PASS = 0
FAIL = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label} {detail}")


def pack(manifest: dict | None = None, *, extra: dict | None = None, raw: bytes | None = None) -> bytes:
    if raw is not None:
        return raw
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest or {
            "slug": "user-uplink-01", "title": "上行帧解析", "category": "协议与通信",
            "difficulty": "easy", "node": "L01-01", "description": "示例",
        }, ensure_ascii=False))
        for name, content in (extra or {"challenge/README.md": "ok"}).items():
            zf.writestr(name, content)
    return buf.getvalue()


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def submit(conn, raw: bytes, **kw):
    return challenge_hub.submit(
        conn, data_b64=b64(raw),
        declaration=kw.get("declaration", "本题目为本人原创，不含恶意代码，不针对真实信息系统"),
        submitter=kw.get("submitter", "tester"),
        team_id=kw.get("team_id", 1),
    )


def offline():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    challenge_hub.init_schema(conn)

    tpl = challenge_hub.template_package()
    m, sha = challenge_hub._inspect_zip(tpl)
    check("示例模板通过静态校验", m["slug"] == "demo-uplink-01" and len(sha) == 64)
    check("模板含声明文件", "DECLARATION.md" in zipfile.ZipFile(io.BytesIO(tpl)).namelist())

    r = submit(conn, pack())
    check("合法题目包提交成功", r["status"] == "pending" and r["port"] >= 17300)
    check("提交记录落库", len(challenge_hub.list_submissions(conn, team_id=1)) == 1)
    check("待审题目不进目录", len(challenge_hub.catalog(conn)) == 0)
    check("同队隔离列表", len(challenge_hub.list_submissions(conn, team_id=2)) == 0)

    cases = [
        ("非法 slug", pack({"slug": "Bad/Slug", "title": "标题", "category": "协议与通信", "difficulty": "easy", "node": "L01-01"})),
        ("非法分类", pack({"slug": "valid-slug", "title": "标题", "category": "其他", "difficulty": "easy", "node": "L01-01"})),
        ("非法节点", pack({"slug": "valid-slug", "title": "标题", "category": "协议与通信", "difficulty": "easy", "node": "X99-99"})),
        ("缺少 manifest", pack(extra={"a.txt": "x"}, raw=(lambda b: b)(b"PK\x05\x06" + b"\x00" * 18))),
        ("路径穿越", pack(extra={"../evil.txt": "x"})),
        ("危险指令", pack({"slug": "valid-slug", "title": "rm -rf /", "category": "协议与通信", "difficulty": "easy", "node": "L01-01"})),
        ("端口越界", pack({"slug": "valid-slug", "title": "标题", "category": "协议与通信", "difficulty": "easy", "node": "L01-01", "port": 22})),
    ]
    for label, raw in cases:
        try:
            submit(conn, raw, submitter="bad-actor")
            check(label + " 被拒绝", False, "未抛错")
        except ValueError:
            check(label + " 被拒绝", True)

    try:
        submit(conn, pack(), declaration="太短")
        check("合规声明过短被拒绝", False, "未抛错")
    except ValueError:
        check("合规声明过短被拒绝", True)

    try:
        submit(conn, pack({"slug": "user-uplink-01", "title": "重复", "category": "协议与通信", "difficulty": "easy", "node": "L01-01"}))
        check("重复 slug 被拒绝", False, "未抛错")
    except ValueError:
        check("重复 slug 被拒绝", True)

    try:
        submit(conn, pack({"slug": "port-clash-01", "title": "端口冲突", "category": "协议与通信", "difficulty": "easy", "node": "L01-01", "port": 17200}))
        check("内置端口冲突被拒绝", False, "未抛错")
    except ValueError:
        check("内置端口冲突被拒绝", True)

    rev = challenge_hub.review(conn, sub_id=r["id"], decision="approve", note="校验通过")
    check("审核通过状态正确", rev["status"] == "approved")
    cat = challenge_hub.catalog(conn)
    check("已上线目录含该题", len(cat) == 1 and cat[0]["slug"] == "user-uplink-01")
    check("目录给出部署位置", cat[0]["deploy_target"] == "targets/community/user-uplink-01/")

    try:
        challenge_hub.review(conn, sub_id=r["id"], decision="reject")
        check("重复审核被拒绝", False, "未抛错")
    except ValueError:
        check("重复审核被拒绝", True)

    r2 = submit(conn, pack({"slug": "user-reject-01", "title": "驳回样例", "category": "密码与弱随机数", "difficulty": "hard", "node": "G01"}))
    challenge_hub.review(conn, sub_id=r2["id"], decision="reject", note="材料不全")
    check("驳回后不进目录", len(challenge_hub.catalog(conn)) == 1)

    os.environ["RANGE_HUB_ADMIN_TOKEN"] = "secret-check"
    try:
        ok, why = challenge_hub.check_admin("wrong")
        check("管理令牌错误被拒", not ok and why == "admin_token_invalid")
        ok, _ = challenge_hub.check_admin("secret-check")
        check("管理令牌正确放行", ok)
    finally:
        os.environ.pop("RANGE_HUB_ADMIN_TOKEN", None)


def req(path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    hdr = {"Content-Type": "application/json"} if data else {}
    hdr.update(headers or {})
    r = urllib.request.Request(BASE + path, data=data, headers=hdr, method="POST" if data else "GET")
    with urllib.request.urlopen(r, timeout=10) as resp:
        return resp.status, resp.read()


def online():
    global PASS, FAIL
    try:
        code, tpl = req("/api/hub/template")
        check("GET /api/hub/template", code == 200 and zipfile.is_zipfile(io.BytesIO(tpl)))
    except Exception as exc:
        print(f"  skip 在线接口（{BASE} 不可达：{exc}）")
        return
    code, raw = req("/api/hub/catalog")
    check("GET /api/hub/catalog", code == 200 and "catalog" in json.loads(raw))
    slug = "smoke-hub-01"
    body = {
        "token": "",
        "submitter": "smoke",
        "declaration": "本题目为本人原创，不含恶意代码，不针对真实信息系统",
        "data_b64": b64(pack({"slug": slug, "title": "联调样例", "category": "协议与通信", "difficulty": "easy", "node": "L01-01"})),
    }
    try:
        code, raw = req("/api/hub/submit", body)
        check("未登录提交被拒", code == 401)
    except urllib.error.HTTPError as exc:
        check("未登录提交被拒", exc.code == 401)


if __name__ == "__main__":
    print("== 离线校验 ==")
    offline()
    if BASE:
        print("== 在线接口 ==")
        online()
    print(f"RESULT: {PASS} PASS / {FAIL} FAIL")
    sys.exit(1 if FAIL else 0)
