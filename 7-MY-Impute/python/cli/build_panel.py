"""
cli/build_panel.py
Phase 1 数据底座构建的命令行入口。

用法：
  python -m cli.build_panel --config configs/build_panel.yaml --out ./panel
  python -m cli.build_panel --check --panel ./panel
"""

import sys
import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="构建 tree-aware mtDNA 填补面板"
    )
    parser.add_argument(
        "--config", default="configs/build_panel.yaml", help="配置文件路径（YAML）"
    )
    parser.add_argument(
        "--out", default="panel", help="面板输出目录"
    )
    parser.add_argument(
        "--check", action="store_true", help="对已有面板做自检（不重新构建）"
    )
    parser.add_argument(
        "--panel", default=None, help="自检时指定面板目录（默认与 --out 相同）"
    )
    args = parser.parse_args(argv)

    # 延迟导入，避免顶层 import 错误影响 argparse
    from panel.build_panel import build_panel, check_panel

    if args.check:
        panel_dir = args.panel or args.out
        check_panel(panel_dir)
    else:
        build_panel(args.config, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
