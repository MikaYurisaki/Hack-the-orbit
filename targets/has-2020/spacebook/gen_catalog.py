#!/usr/bin/env python3
"""按官方 generator/generate.py 的同一逻辑生成 spacebook 星表 test.txt。

官方 generate.py 用 SEED 播种 np.random 后调用 starGen.genStars()，把
(X, Y, Z, mag) 按 ",\\t".join(str(x)) 逐行写出，末尾多一个空行。
这里复刻该逻辑（数据生成方式不变），供附件按队下发。
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "challenge"))

import numpy as np  # noqa: E402
from starGen import genStars  # noqa: E402


def main() -> None:
    seed = int(os.getenv("SEED", "0"))
    out = Path(os.getenv("HAS_CATALOG_OUT", str(HERE / "test.txt")))
    np.random.seed(seed % 0xFFFFFFFF)
    stars_xyzm = genStars()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for row in stars_xyzm:
            f.write(",\t".join(map(lambda x: str(x), row)))
            f.write("\n")
        f.write("\n")
    tmp.replace(out)


if __name__ == "__main__":
    main()
