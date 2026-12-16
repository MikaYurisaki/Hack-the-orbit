"""卫星占领状态机。

CTF 的 flag 证明"我进得去"；占领证明"我出得来、别人进不去、而且这颗星
对我方任务已经失效"。三件事必须同时成立：

1. 可持续 sustainable —— 载荷 / 通信 / 姿控三舱同时被接管，且宣告者能
   当场重放他拿到的两把总线凭据。只打穿一次、凭据已经失效的不算。
2. 排他 exclusive   —— 星上自主故障恢复（FDIR）已被关掉，卫星处于异常姿态。
   运营方在这个窗口里能靠安全模式把它拉回来，就不算占领。
3. 有后果 effect     —— 指向误差 / 链路余量 / 翻滚状态显示这颗星的职能
   真的失效了，不是只在控制台上改了个标记。

三条件同时成立并连续保持 CAPTURE_DWELL_SEC 秒，状态从 CONTENDING 升到
CAPTURED；此后按控制时长 × 轨道权重积分。任一条件掉下去立刻失守，
冻结积分并记一次 lost_count。状态迁移全部落在 SQLite，服务端是唯一可信源。
"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Callable

from . import bus as satbus
from . import challenges, config

# 运营方响应窗口：宣告后要连续保持这么久才真正算占领。
CAPTURE_DWELL_SEC = 12.0
# 每秒基础分；GEO 枢纽权重更高，因为它在拓扑里承载整层中继。
POINTS_PER_SEC = 0.25
ORBIT_WEIGHT = {"leo": 1.0, "meo": 1.5, "geo": 2.0}
FLUSH_INTERVAL = 5.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS capture_state (
  team_id INTEGER NOT NULL,
  sat_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'NOMINAL',
  mechanism TEXT NOT NULL DEFAULT '',
  proof TEXT NOT NULL DEFAULT '',
  started_at TEXT NOT NULL DEFAULT '',
  last_ok TEXT NOT NULL DEFAULT '',
  held_seconds REAL NOT NULL DEFAULT 0,
  lost_count INTEGER NOT NULL DEFAULT 0,
  points INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (team_id, sat_id)
);
CREATE TABLE IF NOT EXISTS capture_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  team_id INTEGER NOT NULL,
  sat_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT ''
);
"""


def orbital_weight(sat_id: str) -> float:
    item = challenges.info(sat_id) or {}
    return ORBIT_WEIGHT.get(item.get("orbit", "leo"), 1.0)


def rate_of(sat_id: str) -> float:
    return POINTS_PER_SEC * orbital_weight(sat_id)


def control_proof(team_id: int | str, sat_id: str, comms_key: str, adcs_key: str) -> str:
    """本次宣告的凭据指纹。只是取证标记，真正的校验每次都重放两把钥匙。"""
    raw = f"{team_id}|{sat_id}|{comms_key.strip()}|{adcs_key.strip()}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


class CaptureEngine:
    """按 (队伍, 卫星) 维护占领状态。DB 是持久层，内存只缓存计时增量。"""

    def __init__(self) -> None:
        self._db = None
        self._get_db: Callable | None = None
        self._event_hook: Callable | None = None
        self._rows: dict[tuple[int, str], dict] = {}
        self._timers: dict[tuple[int, str], float] = {}
        self._loaded = False

    def bind_db(self, getter: Callable) -> None:
        self._get_db = getter

    def bind_event_hook(self, hook: Callable) -> None:
        self._event_hook = hook

    @property
    def db(self):
        if self._get_db is None:
            return None
        return self._get_db()

    # ---------- 持久化 ----------

    def load(self) -> None:
        db = self.db
        if db is None or self._loaded:
            return
        db.executescript(SCHEMA)
        db.commit()
        for row in db.execute("SELECT * FROM capture_state").fetchall():
            key = (int(row["team_id"]), row["sat_id"])
            self._rows[key] = dict(row)
        self._loaded = True

    def _write(self, key: tuple[int, str]) -> None:
        db = self.db
        row = self._rows.get(key)
        if db is None or row is None:
            return
        try:
            db.execute(
                "INSERT OR REPLACE INTO capture_state"
                "(team_id,sat_id,state,mechanism,proof,started_at,last_ok,"
                " held_seconds,lost_count,points,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (key[0], key[1], row["state"], row["mechanism"], row["proof"],
                 row["started_at"], row["last_ok"], round(float(row["held_seconds"]), 3),
                 int(row["lost_count"]), int(row["points"]), row["updated_at"]),
            )
            db.commit()
        except Exception:
            pass

    def _team_score(self, team_id: int) -> int:
        db = self.db
        if db is None:
            return 0
        row = db.execute("SELECT COALESCE(SUM(points),0) AS s FROM capture_state WHERE team_id=?",
                         (team_id,)).fetchone()
        return int(row["s"]) if row else 0

    def total_points(self, team_id: int) -> int:
        """供 main.total_score() 叠加。"""
        key_rows = [r for (tid, _), r in self._rows.items() if tid == int(team_id)]
        if not self._loaded:
            return self._team_score(int(team_id))
        # 内存里未落盘的秒数也算进展示分，避免积分每 5 秒才跳一次。
        pending = sum(
            int(float(r["held_seconds"]) * rate_of(r["sat_id"]) - int(r["points"]))
            for r in key_rows if r["state"] == "CAPTURED"
        )
        return int(sum(int(r["points"]) for r in key_rows)) + max(0, pending)

    def _event(self, team_id: int, sat_id: str, kind: str, detail: str) -> None:
        db = self.db
        if db is not None:
            try:
                db.execute(
                    "INSERT INTO capture_events(ts,team_id,sat_id,kind,detail)"
                    " VALUES(?,?,?,?,?)",
                    (self._now(), team_id, sat_id, kind, detail),
                )
                db.commit()
            except Exception:
                pass
        if self._event_hook:
            try:
                self._event_hook(f"capture_{kind}", f"team#{team_id} {sat_id} {detail}")
            except Exception:
                pass

    @staticmethod
    def _now() -> str:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()

    def _row(self, team_id: int, sat_id: str) -> dict:
        key = (int(team_id), sat_id)
        row = self._rows.get(key)
        if row is None:
            row = {
                "team_id": key[0], "sat_id": sat_id, "state": "NOMINAL",
                "mechanism": "", "proof": "", "started_at": "", "last_ok": "",
                "held_seconds": 0.0, "lost_count": 0, "points": 0,
                "updated_at": "",
            }
            self._rows[key] = row
        return row

    # ---------- 三条件 ----------

    def conditions(self, team_id: int | str, sat_id: str) -> dict:
        bus = satbus.REGISTRY.get(team_id, sat_id)
        q = bus.quality()
        chain = bus.chain_status()
        sustainable = bool(
            bus.payload_owned and bus.comms_stage and bus.adcs_stage
            and bus.comms_auth and bus.adcs_auth
            and chain["coordinated"]
        )
        # 安全模式还开着，星务会自己复位；这时运营方随时能把它拿回去。
        # 姿态异常既看状态机，也看真实指向误差：偏置写进去但还没翻滚时，
        # 星其实已经偏出标称锥了，不能因为状态字段没翻就放过。
        abnormal = (
            bus.state in ("DRIFT", "TUMBLE", "LOST")
            or q["pointing_error_deg"] > satbus.TUMBLE_POINTING_DEG
        )
        exclusive = bool((not bus.safe_mode) and abnormal)
        effect = bool(
            bus.state in ("TUMBLE", "LOST")
            or q["link_margin_db"] < 0
            or q["extra_loss"] >= 0.2
        )
        return {
            "sustainable": sustainable,
            "exclusive": exclusive,
            "effect": effect,
            "ready": sustainable and exclusive and effect,
            "attitude_state": q["attitude_state"],
            "pointing_error_deg": q["pointing_error_deg"],
            "link_margin_db": q["link_margin_db"],
            "extra_loss": q["extra_loss"],
            "safe_mode": q["safe_mode"],
            "stages": dict(bus.summary()["stages"]),
            "chain": chain,
            "uplink_note": q["uplink_note"],
        }

    def check_keys(self, team_id: int | str, sat_id: str,
                   comms_key: str, adcs_key: str) -> bool:
        bus = satbus.REGISTRY.get(team_id, sat_id)
        return bool(
            comms_key and adcs_key
            and hmac.compare_digest(str(comms_key).strip(), bus.comms_token)
            and hmac.compare_digest(str(adcs_key).strip(), bus.adcs_token)
        )

    # ---------- 状态迁移 ----------

    def claim(self, team_id: int, sat_id: str, comms_key: str, adcs_key: str) -> dict:
        self.load()
        if sat_id not in REGISTRY_SATS:
            return {"ok": False, "error": "unknown_satellite"}
        if not self.check_keys(team_id, sat_id, comms_key, adcs_key):
            return {"ok": False, "error": "invalid_control_key",
                    "detail": "两把总线凭据必须对得上当前会话；重放失败说明控制权已丢失"}
        cond = self.conditions(team_id, sat_id)
        if not cond["sustainable"]:
            return {"ok": False, "error": "control_not_reproducible", "conditions": cond,
                    "detail": "三舱没有同时被接管：载荷 → 通信 → 姿控必须全部打通"}
        if not cond["exclusive"]:
            return {"ok": False, "error": "operator_can_recover", "conditions": cond,
                    "detail": "安全模式仍开着或姿态正常：运营方能在窗口内把它拉回来"}
        if not cond["effect"]:
            return {"ok": False, "error": "no_mission_effect", "conditions": cond,
                    "detail": "链路余量与姿态都还正常：这颗星的任务没有真的失效"}

        row = self._row(team_id, sat_id)
        row.update({
            "state": "CONTENDING",
            "mechanism": "three-bay-replay",
            "proof": control_proof(team_id, sat_id, comms_key, adcs_key),
            "started_at": self._now(),
            "last_ok": self._now(),
            "held_seconds": 0.0,
            "points": 0,
            "updated_at": self._now(),
        })
        key = (int(team_id), sat_id)
        self._timers[key] = time.time()
        self._write(key)
        self._event(team_id, sat_id, "claim", "control claimed, waiting for dwell window")
        return {"ok": True, "state": "CONTENDING", "dwell_sec": CAPTURE_DWELL_SEC,
                "conditions": cond}

    def refresh(self) -> None:
        """由主 tick 调用：推进宣告窗口、累计控制时长、检测失守。"""
        self.load()
        if not self._rows:
            return
        now = time.time()
        for key, row in list(self._rows.items()):
            state = row["state"]
            if state not in ("CONTENDING", "CAPTURED"):
                continue
            cond = self.conditions(key[0], key[1])
            if not cond["ready"]:
                reason = ",".join(k for k in ("sustainable", "exclusive", "effect")
                                  if not cond[k])
                row.update({
                    "state": "LOST", "held_seconds": float(row["held_seconds"]),
                    "lost_count": int(row["lost_count"]) + 1,
                    "last_ok": self._now(), "updated_at": self._now(),
                })
                self._timers.pop(key, None)
                self._write(key)
                self._event(key[0], key[1], "lost", f"control lost: {reason}")
                continue

            t0 = self._timers.get(key, now)
            if state == "CONTENDING":
                if now - t0 >= CAPTURE_DWELL_SEC:
                    row["state"] = "CAPTURED"
                    row["started_at"] = self._now()
                    self._timers[key] = now
                    self._write(key)
                    self._event(key[0], key[1], "captured",
                                f"held under {cond['attitude_state']}, "
                                f"margin {cond['link_margin_db']}dB")
                # 窗口没走完就继续等，不能掉进下面的 CAPTURED 计时分支。
                continue

            # CAPTURED：按真实墙钟累计，不随仿真倍速放大。
            elapsed = max(0.0, now - t0)
            self._timers[key] = now
            row["held_seconds"] = float(row["held_seconds"]) + elapsed
            row["last_ok"] = self._now()
            target = int(float(row["held_seconds"]) * rate_of(row["sat_id"]))
            if target > int(row["points"]):
                row["points"] = target

        # 状态迁移已经各自落盘；这里只做积分的周期性快照，不必每半秒写一次。
        if now - getattr(self, "_last_flush", 0.0) >= FLUSH_INTERVAL:
            for key, row in list(self._rows.items()):
                if row["state"] == "CAPTURED":
                    self._write(key)
            self._last_flush = now

    def release(self, team_id: int, sat_id: str, reason: str = "operator repair") -> dict:
        """运营方/地面干预：立刻解除占领，冻结积分。"""
        self.load()
        key = (int(team_id), sat_id)
        row = self._row(team_id, sat_id)
        if row["state"] in ("NOMINAL", "LOST"):
            return {"ok": False, "state": row["state"]}
        row["state"] = "LOST"
        row["lost_count"] = int(row["lost_count"]) + 1
        row["updated_at"] = self._now()
        self._timers.pop(key, None)
        self._write(key)
        self._event(team_id, sat_id, "lost", reason)
        return {"ok": True, "state": "LOST"}

    def reset(self, team_id: int, sat_id: str) -> dict:
        """回归测试与演练重置：清掉这颗星的占领记录。"""
        self.load()
        key = (int(team_id), sat_id)
        self._rows.pop(key, None)
        self._timers.pop(key, None)
        db = self.db
        if db is not None:
            try:
                db.execute("DELETE FROM capture_state WHERE team_id=? AND sat_id=?", key)
                db.commit()
            except Exception:
                pass
        return {"ok": True}

    # ---------- 展示 ----------

    def global_status(self) -> dict:
        """教师端全局计数，不暴露队伍归属细节。"""
        self.load()
        states = [r["state"] for r in self._rows.values()]
        return {
            "captured": states.count("CAPTURED"),
            "contending": states.count("CONTENDING"),
            "lost_events": int(sum(int(r["lost_count"]) for r in self._rows.values())),
        }

    def status(self, team_id: int | str, sat_id: str | None = None) -> dict:
        self.load()
        tid = int(team_id)
        rows = [dict(r) for (owner, _), r in self._rows.items() if owner == tid]
        if sat_id:
            rows = [r for r in rows if r["sat_id"] == sat_id]
        for r in rows:
            r["conditions"] = self.conditions(tid, r["sat_id"])
            r["rate_per_sec"] = round(rate_of(r["sat_id"]), 3)
            r["dwell_left"] = max(
                0.0, CAPTURE_DWELL_SEC - (time.time() - self._timers[(tid, r["sat_id"])])
            ) if r["state"] == "CONTENDING" and (tid, r["sat_id"]) in self._timers else 0.0
        db = self.db
        events = []
        if db is not None:
            try:
                q = ("SELECT ts,sat_id,kind,detail FROM capture_events "
                     "WHERE team_id=? ORDER BY id DESC LIMIT 20")
                args = (tid,)
                if sat_id:
                    q = ("SELECT ts,sat_id,kind,detail FROM capture_events "
                         "WHERE team_id=? AND sat_id=? ORDER BY id DESC LIMIT 20")
                    args = (tid, sat_id)
                events = [dict(e) for e in db.execute(q, args).fetchall()]
            except Exception:
                pass
        captured = [r for r in rows if r["state"] == "CAPTURED"]
        return {
            "state": (
                (rows[0]["state"] if rows else "NOMINAL") if sat_id
                else ("CAPTURED" if captured else
                      ("CONTENDING" if any(r["state"] == "CONTENDING" for r in rows)
                       else "NOMINAL"))
            ),
            "conditions": self.conditions(tid, sat_id) if sat_id else None,
            "satellites": rows,
            "points": int(sum(int(r["points"]) for r in rows)),
            "captured_count": len(captured),
            "lost_count": int(sum(int(r["lost_count"]) for r in rows)),
            "held_seconds": round(sum(float(r["held_seconds"]) for r in rows), 1),
            "events": events,
            "dwell_sec": CAPTURE_DWELL_SEC,
        }


REGISTRY = CaptureEngine()

# 延迟绑定：challenges.REGISTRY 在模块导入时已构建，这里只是取一份引用，
# 避免每次 claim 都重新推导星座。
REGISTRY_SATS = set(challenges.REGISTRY)
