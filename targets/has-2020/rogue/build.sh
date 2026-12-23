#!/bin/bash
# 构建 rogue 的两个官方 C++ 工具：create_wav（生成附件）与 rx_wav（解题相关）
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HERE/gen_bin"
(cd "$HERE/gen_tool" && make >/dev/null && cp create_wav "$HERE/gen_bin/create_wav")
(cd "$HERE/solver_tool" && make >/dev/null)
ls -la "$HERE/gen_bin/create_wav" "$HERE/solver_tool/rx_wav"
