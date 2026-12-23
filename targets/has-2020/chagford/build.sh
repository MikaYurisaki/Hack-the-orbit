#!/bin/bash
# 构建 chagford(Mokey in the Middle) 的 challenge / autoClient。
# 源来自官方 hackasat-qualifier-2020/chagford/src，仅做两处最小改动：
#   1) satallite.c 支持 LISTEN_PORT 环境变量（每队独立端口，不再都抢 8008）
#   2) autoClient.c 把生成抓包时的 sleep(10) 改为 20ms（只影响抓包耗时，不影响报文）
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/src"
OUT="$HERE/bin"
BUILD="${TMPDIR:-/tmp}/chagford-build-$$"
trap 'rm -rf "$BUILD"' EXIT
mkdir -p "$BUILD" "$OUT"
cp "$SRC"/*.c "$SRC"/*.h "$SRC"/Makefile "$BUILD"/

python3 - "$BUILD/satallite.c" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8", errors="replace").read()
old = "port = atoi(PORT);  //PORT is defined in command.h"
new = ('const char *_lp = getenv("LISTEN_PORT");\n'
       '\tport = _lp ? (unsigned int)atoi(_lp) : (unsigned int)atoi(PORT);')
assert old in s, "satallite.c 未匹配到端口赋值"
s = s.replace(old, new, 1)
open(p, "w", encoding="utf-8").write(s)
PY

python3 - "$BUILD/autoClient.c" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8", errors="replace").read()
assert "sleep(10);" in s
s = s.replace("sleep(10);", "usleep(20000);")
open(p, "w", encoding="utf-8").write(s)
PY

make -C "$BUILD" CFLAGS="-O0 -g -fcommon -Wall -Wextra -Wno-cast-function-type" challenge autoClient >/dev/null
cp "$BUILD/challenge" "$BUILD/autoClient" "$OUT/"
chmod +x "$OUT/challenge" "$OUT/autoClient"
echo "built: $OUT/challenge $OUT/autoClient"
