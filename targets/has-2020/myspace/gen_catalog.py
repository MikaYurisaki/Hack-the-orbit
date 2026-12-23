"""按官方 generator 逻辑，用同一 SEED 生成 myspace 星表 test.txt（附件）。"""
import os
import sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "challenge"))

from starGen import genStars  # noqa: E402


def dump_stars(stars_xyzm, path):
    with open(path, "w", encoding="utf-8") as f:
        for row in stars_xyzm:
            f.write(",\t".join(map(lambda x: str(x), row)))
            f.write("\n")
        f.write("\n")


if __name__ == "__main__":
    seed = int(os.getenv("SEED", "0"))
    out = os.getenv("HAS_CATALOG_OUT", "/tmp/test.txt")
    np.random.seed(seed % 0xFFFFFFFF)
    stars = genStars()
    dump_stars(stars, out)
    print(out)
