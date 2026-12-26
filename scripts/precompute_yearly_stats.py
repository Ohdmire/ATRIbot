"""预计算所有绑定用户的年度统计（每人每年一份）。

用法:
    MONGO_URI='mongodb://host:27017/osu' .venv/bin/python scripts/precompute_yearly_stats.py
    ... --year 2025 --workers 6
"""

import argparse
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ATRIlib.DB.pipeline_yearly import precompute_yearly_stats


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--year", type=int, default=None)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    started = time.monotonic()
    total = precompute_yearly_stats(workers=args.workers, year=args.year)
    logging.info("完成 %s 人，耗时 %.1fs", total, time.monotonic() - started)
    return 0


if __name__ == "__main__":
    sys.exit(main())