"""
panel/build_node_table.py
从 phylotree JSON 提取节点表，输出 nodes.parquet。
"""

import sys
import json
import argparse
import logging
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def build_node_table(json_path: str | Path) -> pd.DataFrame:
    """
    读取 phylotree JSON，构建节点表。

    参数
    ----
    json_path : 路径，phylotree_build_17.3.json

    返回
    ----
    DataFrame，列：node_id, parent_id, level, lineage
    """
    json_path = Path(json_path)
    logger.info(f"读取系统发育树 JSON：{json_path}")

    with open(json_path, encoding="utf-8") as fh:
        tree = json.load(fh)

    haplogroups: dict = tree["haplogroups"]
    logger.info(f"节点总数：{len(haplogroups)}")

    records = []
    for node_id, attrs in haplogroups.items():
        parent_id = attrs.get("parent")          # 根节点此字段为 None 或缺失
        level = attrs.get("level", 0)
        lineage = attrs.get("lineage", [])       # 列表，从根到当前节点
        records.append({
            "node_id": node_id,
            "parent_id": parent_id if parent_id else None,
            "level": int(level),
            "lineage": lineage,
        })

    df = pd.DataFrame(records)

    # 根节点标记（lineage 只包含自身，或 parent_id 为空）
    root_nodes = df[df["parent_id"].isna()]
    logger.info(f"根节点数：{len(root_nodes)}，示例：{root_nodes['node_id'].tolist()[:3]}")

    return df


def save_node_table(df: pd.DataFrame, out_dir: str | Path) -> Path:
    """保存节点表到 parquet 文件"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "nodes.parquet"
    df.to_parquet(out_path, index=False)
    logger.info(f"节点表已保存：{out_path}（{len(df)} 行）")
    return out_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="构建节点表 nodes.parquet")
    parser.add_argument("--json", required=True, help="phylotree JSON 路径")
    parser.add_argument("--out", required=True, help="输出目录（存放 nodes.parquet）")
    args = parser.parse_args(argv)

    df = build_node_table(args.json)
    save_node_table(df, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
