"""
panel/build_descendant_index.py
基于节点 parent 链，预计算每个节点的后代样本索引。

输出：
  - descendant_index.parquet：node_id, sample_ids (list), n_samples
  - sample_to_ancestors.parquet：sample_id, ancestor_node_ids (list)（调试用）
"""

import sys
import argparse
import logging
from collections import defaultdict
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def build_children_map(nodes_df: pd.DataFrame) -> dict[str, list[str]]:
    """
    从节点表构建 parent → children 映射。

    返回 dict：node_id → list[child_node_id]
    """
    children: dict[str, list[str]] = defaultdict(list)
    for _, row in nodes_df.iterrows():
        parent = row["parent_id"]
        child = row["node_id"]
        if parent is not None and not (isinstance(parent, float)):
            # pandas 读 parquet 时 None 可能变成 NaN
            children[str(parent)].append(child)
    return dict(children)


def get_all_descendants(
    node_id: str, children_map: dict[str, list[str]]
) -> set[str]:
    """
    递归获取某节点下所有后代节点 ID（不含自身）。
    使用迭代（避免递归栈溢出）。
    """
    descendants = set()
    stack = children_map.get(node_id, [])[:]
    while stack:
        child = stack.pop()
        if child not in descendants:
            descendants.add(child)
            stack.extend(children_map.get(child, []))
    return descendants


def build_descendant_index(
    nodes_df: pd.DataFrame,
    samples_df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    构建后代样本索引和反向映射。

    参数
    ----
    nodes_df   : 节点表（含 node_id, parent_id）
    samples_df : 样本表（含 sample_id, haplogroup）

    返回
    ----
    descendant_index_df    : node_id, sample_ids (list[str]), n_samples
    sample_to_ancestors_df : sample_id, ancestor_node_ids (list[str])
    """
    children_map = build_children_map(nodes_df)
    all_node_ids = nodes_df["node_id"].tolist()

    # haplogroup → sample_ids 映射
    hg_to_samples: dict[str, list[str]] = defaultdict(list)
    for _, row in samples_df.iterrows():
        hg_to_samples[row["haplogroup"]].append(row["sample_id"])

    logger.info(f"计算 {len(all_node_ids)} 个节点的后代样本索引...")

    # 预计算所有节点的后代集合
    descendant_nodes_cache: dict[str, set[str]] = {}
    for node_id in all_node_ids:
        descendant_nodes_cache[node_id] = get_all_descendants(node_id, children_map)

    # 构建 descendant_index
    index_records = []
    for node_id in all_node_ids:
        # 该节点自身 + 所有后代节点的样本
        relevant_nodes = descendant_nodes_cache[node_id] | {node_id}
        sample_ids = []
        for nid in relevant_nodes:
            sample_ids.extend(hg_to_samples.get(nid, []))
        sample_ids = sorted(set(sample_ids))    # 去重排序
        index_records.append({
            "node_id": node_id,
            "sample_ids": sample_ids,
            "n_samples": len(sample_ids),
        })

    descendant_df = pd.DataFrame(index_records)
    logger.info(
        f"后代样本索引构建完成，总行数 {len(descendant_df)}，"
        f"有样本节点数 {(descendant_df['n_samples'] > 0).sum()}"
    )

    # 构建反向映射：每个样本的所有祖先节点
    # 通过 lineage 字段（已在 nodes_df 中）
    reverse_records = []
    node_lineage: dict[str, list[str]] = {}
    for _, row in nodes_df.iterrows():
        node_lineage[row["node_id"]] = row["lineage"] if isinstance(row["lineage"], list) else []

    for _, row in samples_df.iterrows():
        sid = row["sample_id"]
        hg = row["haplogroup"]
        ancestors = node_lineage.get(hg, [])
        reverse_records.append({
            "sample_id": sid,
            "ancestor_node_ids": ancestors,
        })

    reverse_df = pd.DataFrame(reverse_records)
    logger.info(f"反向映射构建完成，总行数 {len(reverse_df)}")

    return descendant_df, reverse_df


def save_descendant_index(
    descendant_df: pd.DataFrame,
    reverse_df: pd.DataFrame,
    out_dir: str | Path,
) -> None:
    """保存后代索引到 parquet 文件"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    idx_path = out_dir / "descendant_index.parquet"
    descendant_df.to_parquet(idx_path, index=False)
    logger.info(f"后代样本索引已保存：{idx_path}")

    rev_path = out_dir / "sample_to_ancestors.parquet"
    reverse_df.to_parquet(rev_path, index=False)
    logger.info(f"反向映射已保存：{rev_path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="构建后代样本索引")
    parser.add_argument("--nodes", required=True, help="nodes.parquet 路径")
    parser.add_argument("--samples", required=True, help="samples.parquet 路径")
    parser.add_argument("--out", required=True, help="输出目录")
    args = parser.parse_args(argv)

    nodes_df = pd.read_parquet(args.nodes)
    samples_df = pd.read_parquet(args.samples)

    descendant_df, reverse_df = build_descendant_index(nodes_df, samples_df)
    save_descendant_index(descendant_df, reverse_df, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
