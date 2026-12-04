"""双交付形态回归：CTF 公开版 / 演练专业版。

    python tests/edition_test.py [BASE_URL]

配置部分不依赖服务进程，直接以不同环境变量加载 app.config；
接口部分按当前服务实际形态校验闸门，两种部署都能跑。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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


def config_under(edition: str) -> dict:
    env = dict(os.environ, RANGE_EDITION=edition)
    code = (
        "import json; from app import config;"
        "print(json.dumps({'edition': config.EDITION, 'features': config.EDITION_FEATURES[config.EDITION],"
        "'capture': config.edition_feature('capture'),"
        "'blue': config.edition_feature('blue'),"
        "'teacher': config.edition_feature('teacher')}))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=env,
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def api_status(path: str) -> tuple[int, dict]:
    req = urllib.request.Request(BASE + path)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.load(exc)
        except Exception:
            return exc.code, {}


def main() -> None:
    print("== 配置形态 ==")
    ctf = config_under("ctf")
    full = config_under("range")
    bogus = config_under("not-a-real-edition")
    check("ctf 形态被识别", ctf["edition"] == "ctf", str(ctf["edition"]))
    check("ctf 不开放占领", ctf["capture"] is False)
    check("ctf 不开放蓝军", ctf["blue"] is False)
    check("ctf 不开放教师端", ctf["teacher"] is False)
    check("ctf 有中文标签", bool(ctf["features"]["label"]))
    check("专业版开放占领", full["capture"] is True)
    check("专业版开放蓝军", full["blue"] is True)
    check("专业版开放教师端", full["teacher"] is True)
    check("未知形态回落到专业版", bogus["edition"] == "range", str(bogus["edition"]))

    print("== 服务形态 ==")
    try:
        status, health = api_status("/api/health")
    except Exception as exc:
        check("服务可达", False, str(exc))
        print(f"\n{PASS} passed, {FAIL} failed")
        sys.exit(1)
    check("health 可达", status == 200, str(status))
    edition = health.get("edition")
    check("health 下发形态", edition in ("ctf", "range"), str(edition))
    expect = config_under(edition or "range")
    check("health 下发能力表", (health.get("features") or {}).get("capture") == expect["capture"])
    check("health 下发形态标签", bool(health.get("edition_label")))

    print("== 接口闸门 ==")
    for path in ("/api/capture?token=edition-probe", "/api/blue?token=edition-probe",
                 "/api/teacher/summary"):
        code, body = api_status(path)
        if expect["capture"] and "capture" in path:
            check(f"{path} 在专业版可达", code in (200, 401), f"got {code} {body}")
        elif expect["blue"] and "blue" in path:
            check(f"{path} 在专业版可达", code in (200, 401), f"got {code} {body}")
        elif expect["teacher"] and "teacher" in path:
            check(f"{path} 在专业版可达", code in (200, 401), f"got {code} {body}")
        else:
            check(f"{path} 已关闭", code == 404 and body.get("error") == "feature_disabled",
                  f"got {code} {body}")

    print(f"\n{PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
