"""
tools/build_node_priors.py
从 samples.parquet 计算每个节点的直接分配样本数，写出 node_sample_counts.json。
供 C1 频率先验使用：count_c ∝ P(sample's haplogroup == c) 经验估计。

注意：使用直接分配计数（每个样本只在其最具体节点计一次），
不使用累积后代计数（会严重夸大高层祖先节点的先验，导致低覆盖时定位偏向 L3/mt-MRCA 等大分支）。

用法：
  python python/tools/build_node_priors.py \
      --samples  panel/samples.parquet \
      --nodes    panel/nodes.parquet \
      --output   panel/node_sample_counts.json
"""

import sys
import json
import argparse
import logging
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def build_direct_counts(samples_parquet: Path, nodes_parquet: Path) -> dict[str, int]:
    sp = pd.read_parquet(samples_parquet)
    nd = pd.read_parquet(nodes_parquet)

    # 直接分配：每个样本的 haplogroup 字段即其最具体的归属节点
    direct = sp["haplogroup"].value_counts().to_dict()

    # 对所有节点赋初始计数（未匹配到样本的节点 → 0）
    all_nodes = set(str(nid) for nid in nd["node_id"])
    counts = {nid: int(direct.get(nid, 0)) for nid in all_nodes}

    assigned = sum(1 for v in counts.values() if v > 0)
    total    = sum(counts.values())
    logger.info(f"节点总数：{len(counts)}，有直接分配样本的节点：{assigned}，总计数：{total}")
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="预计算节点直接分配样本数（C1 频率先验）")
    parser.add_argument("--samples", required=True, help="samples.parquet 路径（含 haplogroup 列）")
    parser.add_argument("--nodes",   required=True, help="nodes.parquet 路径")
    parser.add_argument("--output",  required=True, help="输出 node_sample_counts.json 路径")
    args = parser.parse_args(argv)

    counts = build_direct_counts(Path(args.samples), Path(args.nodes))

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(counts, f)
    logger.info(f"已写出：{out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
