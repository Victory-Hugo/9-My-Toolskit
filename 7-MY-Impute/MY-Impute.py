#!/usr/bin/env python3
"""MY-Impute 主程序入口（免安装直接运行）。

用法:
    python MY-Impute.py --help
    python MY-Impute.py impute --input sample.vcf.gz --out output/

等价于安装后的 `my-impute` 命令。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "python"))

from my_impute.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
