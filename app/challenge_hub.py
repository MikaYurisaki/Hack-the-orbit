"""题目自主接入与合规审核模块（Challenge Hub）。

面向教师与题目作者：按规范打包上传自研 CTF 卫星题目，系统做静态校验、
合规声明留痕与人工审核，审核通过后登记到统一题目目录，由平台方按登记
信息部署接入。上传包不在此模块内执行，不接触轨道内核与现有题库。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import os
import re
import sqlite3
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import config

PKG_DIR = config.DATA_DIR / "hub_packages"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,31}$")
CATEGORIES = (
    "星载嵌入式", "载荷与图像", "地面站运维",
    "协议与通信", "密码与弱随机数", "网络渗透",
)
DIFFICULTIES = ("easy", "medium", "hard")
PORT_MIN, PORT_MAX = 17300, 17999
MAX_ZIP_BYTES = 8 * 1024 * 1024
MAX_FILES = 64
MAX_UNPACK_BYTES = 32 * 1024 * 1024
DANGEROUS = ("rm -rf", "mkfs", "dd if=", "iptables", "shutdown", "reboot", "/dev/sda")

SCHEMA = """
CREATE TABLE IF NOT EXISTS hub_submissions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  category TEXT NOT NULL,
  difficulty TEXT NOT NULL,
  node TEXT NOT NULL,
  port INTEGER,
  submitter TEXT NOT NULL,
  team_id INTEGER,
  status TEXT NOT NULL DEFAULT 'pending',
  sha256 TEXT NOT NULL,
  manifest TEXT NOT NULL,
  declaration TEXT NOT NULL,
  review_note TEXT NOT NULL DEFAULT '',
  reviewed_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  reviewed_at TEXT NOT NULL DEFAULT ''
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    PKG_DIR.mkdir(parents=True, exist_ok=True)


def admin_token() -> str:
    return os.environ.get("RANGE_HUB_ADMIN_TOKEN", "")


def check_admin(header_token: str | None) -> tuple[bool, str]:
    expected = admin_token()
    if not expected:
        # 与现有教师端一致：未单独配置管理令牌时由平台方在授权环境内审核
        return True, ""
    if header_token != expected:
        return False, "admin_token_invalid"
    return True, ""


def valid_nodes() -> set[str]:
    nodes = {n["id"] for n in config.CONSTELLATIONS.get("leo", [])}
    for key in ("meo", "geo"):
        nodes |= {n["id"] for n in config.CONSTELLATIONS.get(key, [])}
    nodes |= {g["id"] for g in config.GROUND_STATIONS}
    return nodes


def used_ports(conn: sqlite3.Connection) -> set[int]:
    from . import has
    ports = {int(v.get("port")) for v in has.DEPLOYED.values() if v.get("port")}
    ports |= {int(r["port"]) for r in conn.execute(
        "SELECT port FROM hub_submissions WHERE status='approved' AND port IS NOT NULL"
    )}
    return ports


def _allocate_port(conn: sqlite3.Connection, want: int | None) -> int | None:
    taken = used_ports(conn)
    if want is not None:
        if not isinstance(want, int) or isinstance(want, bool) or want < PORT_MIN or want > PORT_MAX:
            raise ValueError(f"port 须在 {PORT_MIN}-{PORT_MAX} 之间")
        if want in taken:
            raise ValueError("port 已被占用")
        return want
    for p in range(PORT_MIN, PORT_MAX + 1):
        if p not in taken:
            return p
    raise ValueError("可用题目端口已分配完")


def _inspect_zip(raw: bytes) -> tuple[dict, str]:
    """只做静态检查，不解压执行任何文件。返回 (manifest, sha256)。"""
    if len(raw) > MAX_ZIP_BYTES:
        raise ValueError("题目包超过 8 MB 上限")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError("不是有效的 zip 题目包") from exc
    infos = zf.infolist()
    if not infos or len(infos) > MAX_FILES:
        raise ValueError("题目包文件数量须在 1-64 之间")
    total = 0
    for info in infos:
        name = info.filename
        if name.startswith("/") or "\\" in name or ".." in name.split("/"):
            raise ValueError(f"压缩包含非法路径：{name}")
        if info.is_dir():
            continue
        # 拒绝符号链接（Unix 模式高 4 位为 012）
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError(f"压缩包含符号链接：{name}")
        total += info.file_size
        if total > MAX_UNPACK_BYTES:
            raise ValueError("解压后总大小超过 32 MB 上限")
    try:
        manifest_raw = zf.read("manifest.json")
    except KeyError as exc:
        raise ValueError("缺少 manifest.json") from exc
    try:
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("manifest.json 不是合法 UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json 顶层须为对象")
    blob = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
    if any(word in blob.lower() for word in DANGEROUS):
        raise ValueError("manifest 含禁止的系统危险指令")
    for key in ("slug", "title", "category", "difficulty", "node"):
        if not manifest.get(key) or not isinstance(manifest[key], str):
            raise ValueError(f"manifest 缺少必填字符串字段：{key}")
    slug = manifest["slug"].strip()
    if not SLUG_RE.match(slug):
        raise ValueError("slug 须为 3-32 位小写字母、数字或连字符")
    if manifest["category"] not in CATEGORIES:
        raise ValueError("category 不在六类题目范围内")
    if manifest["difficulty"] not in DIFFICULTIES:
        raise ValueError("difficulty 须为 easy / medium / hard")
    node = manifest["node"].strip()
    if node not in valid_nodes():
        raise ValueError("node 不是当前星座的合法星/地面站节点")
    title = manifest["title"].strip()
    if not (2 <= len(title) <= 64):
        raise ValueError("title 长度须为 2-64 个字符")
    if manifest.get("port") not in (None, ""):
        try:
            manifest["port"] = int(manifest["port"])
        except (TypeError, ValueError) as exc:
            raise ValueError("port 须为整数") from exc
    else:
        manifest["port"] = None
    manifest["slug"], manifest["title"], manifest["node"] = slug, title, node
    manifest.setdefault("description", "")
    manifest.setdefault("attach_name", "")
    return manifest, hashlib.sha256(raw).hexdigest()


def decode_package(data_b64: str) -> bytes:
    try:
        return base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("题目包数据不是合法 base64") from exc


def submit(
    conn: sqlite3.Connection,
    *,
    data_b64: str,
    declaration: str,
    submitter: str,
    team_id: int | None = None,
) -> dict:
    declaration = (declaration or "").strip()
    submitter = (submitter or "").strip()
    if len(submitter) < 2 or len(submitter) > 24:
        raise ValueError("提交人代号须为 2-24 个字符")
    if len(declaration) < 12 or not any(k in declaration for k in ("原创", "授权", "自有")):
        raise ValueError("须填写不少于 12 字的原创或已获授权合规声明")
    raw = decode_package(data_b64)
    manifest, sha = _inspect_zip(raw)
    slug = manifest["slug"]
    if conn.execute("SELECT 1 FROM hub_submissions WHERE slug=?", (slug,)).fetchone():
        raise ValueError(f"slug 已存在：{slug}")
    port = _allocate_port(conn, manifest["port"])
    manifest["port"] = port
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    (PKG_DIR / f"{slug}.zip").write_bytes(raw)
    ts = now_iso()
    conn.execute(
        """INSERT INTO hub_submissions
           (slug,title,category,difficulty,node,port,submitter,team_id,status,sha256,
            manifest,declaration,created_at)
           VALUES (?,?,?,?,?,?,?,?,'pending',?,?,?,?)""",
        (
            slug, manifest["title"], manifest["category"], manifest["difficulty"],
            manifest["node"], port, submitter, team_id, sha,
            json.dumps(manifest, ensure_ascii=False), declaration, ts,
        ),
    )
    conn.commit()
    return {
        "id": conn.execute("SELECT last_insert_rowid() AS n").fetchone()["n"],
        "slug": slug, "status": "pending", "sha256": sha, "port": port,
        "manifest": manifest, "created_at": ts,
    }


def list_submissions(conn: sqlite3.Connection, *, team_id: int | None = None, admin: bool = False) -> list[dict]:
    if admin:
        rows = conn.execute("SELECT * FROM hub_submissions ORDER BY id DESC").fetchall()
    elif team_id is not None:
        rows = conn.execute(
            "SELECT * FROM hub_submissions WHERE team_id=? ORDER BY id DESC", (team_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM hub_submissions WHERE team_id IS NULL ORDER BY id DESC"
        ).fetchall()
    out = []
    for r in rows:
        out.append({
            "id": r["id"], "slug": r["slug"], "title": r["title"],
            "category": r["category"], "difficulty": r["difficulty"],
            "node": r["node"], "port": r["port"], "submitter": r["submitter"],
            "status": r["status"], "sha256": r["sha256"],
            "declaration": r["declaration"], "review_note": r["review_note"],
            "created_at": r["created_at"], "reviewed_at": r["reviewed_at"],
        })
    return out


def review(conn: sqlite3.Connection, *, sub_id: int, decision: str, note: str = "", reviewer: str = "platform") -> dict:
    if decision not in ("approve", "reject"):
        raise ValueError("decision 须为 approve 或 reject")
    row = conn.execute("SELECT * FROM hub_submissions WHERE id=?", (sub_id,)).fetchone()
    if row is None:
        raise ValueError("提交记录不存在")
    if row["status"] != "pending":
        raise ValueError("该提交已审核，不能重复处理")
    status = "approved" if decision == "approve" else "rejected"
    manifest = json.loads(row["manifest"])
    if decision == "approve":
        taken = used_ports(conn)
        if manifest.get("port") in taken:
            raise ValueError("目标端口已被占用，请重新分配后再审核")
    ts = now_iso()
    conn.execute(
        "UPDATE hub_submissions SET status=?,review_note=?,reviewed_by=?,reviewed_at=? WHERE id=?",
        (status, (note or "").strip(), reviewer, ts, sub_id),
    )
    conn.commit()
    return {
        "id": sub_id, "slug": row["slug"], "status": status,
        "review_note": (note or "").strip(), "reviewed_at": ts,
    }


def catalog(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM hub_submissions WHERE status='approved' ORDER BY id"
    ).fetchall()
    out = []
    for r in rows:
        m = json.loads(r["manifest"])
        out.append({
            "slug": r["slug"], "title": r["title"], "category": r["category"],
            "difficulty": r["difficulty"], "node": r["node"], "port": r["port"],
            "attach_name": m.get("attach_name", ""), "description": m.get("description", ""),
            "submitter": r["submitter"], "sha256": r["sha256"],
            "approved_at": r["reviewed_at"],
            "deploy_target": f"targets/community/{r['slug']}/",
        })
    return out


def template_package() -> bytes:
    """生成一份可直接修改的示例题目包，便于作者按规范提交。"""
    manifest = {
        "slug": "demo-uplink-01",
        "title": "上行遥测帧解析",
        "category": "协议与通信",
        "difficulty": "easy",
        "node": "L01-01",
        "port": None,
        "description": "在给定遥测帧中找出异常字段并提交 flag",
        "attach_name": "telemetry.bin",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("challenge/README.md", "在此放置题目服务程序或 Dockerfile\n")
        zf.writestr("solver/README.md", "可选：参考解与验证步骤\n")
        zf.writestr("DECLARATION.md", "本题目为原创作品，不含恶意代码，不针对真实信息系统\n")
    return buf.getvalue()
