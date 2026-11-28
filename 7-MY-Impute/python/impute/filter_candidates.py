"""
impute/filter_candidates.py
============================
B2：候选节点的树拓扑 / 谱系距离过滤。

动机（由 B1 诊断定量证实）：似然窗口选出的候选集中，若混入与主候选
分属不同支系（跨宏单倍群）的"无关候选"，它们会把自身的 ALT 等位带进
加权投票，造成假阳性。本模块在 select_candidates 之后、collect_haplotypes
之前，剔除谱系距离过远的离群候选，并对保留候选重新归一化权重。

谱系距离定义（利用 nodes.parquet 的 lineage 列，即从根到节点的路径）：
  设两节点的 lineage 路径为 La、Lb，最长公共前缀长度为 c（= 最近公共祖先深度），
  树上边数距离 = (len(La) - c) + (len(Lb) - c)。
同宏单倍群的相邻子支距离很小（约 2~6），跨宏单倍群需上溯到 N/L3 级别，
距离很大（约 ≥15），因此一个中等阈值即可分离两者。

锚点取**最高分候选**（select_candidates 已按分数降序排列，故为第 0 个）。
"""

import sys
import argparse
import logging

import numpy as np

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def _softmax(x: np.ndarray) -> np.ndarray:
    x_shifted = x - x.max()
    exp_x = np.exp(x_shifted)
    return exp_x / exp_x.sum()


def build_lineage_map(nodes_df) -> dict[str, list]:
    """从 nodes_df 构建 {node_id: lineage_list}。"""
    lineage_map: dict[str, list] = {}
    for node_id, lineage in zip(nodes_df["node_id"], nodes_df["lineage"]):
        lineage_map[str(node_id)] = list(lineage) if lineage is not None else [str(node_id)]
    return lineage_map


def tree_distance(lineage_a: list, lineage_b: list) -> int:
    """两节点在树上的边数距离（基于 lineage 路径的最长公共前缀 = LCA 深度）。"""
    common = 0
    for x, y in zip(lineage_a, lineage_b):
        if x == y:
            common += 1
        else:
            break
    return (len(lineage_a) - common) + (len(lineage_b) - common)


def filter_candidates_by_topology(
    cand_indices: np.ndarray,
    cand_weights: np.ndarray,
    scores: np.ndarray,
    node_ids: np.ndarray,
    lineage_map: dict[str, list],
    max_dist: int,
) -> tuple[np.ndarray, np.ndarray]:
    """
    剔除与锚点（最高分候选）谱系距离 > max_dist 的离群候选，重算权重。

    参数
    ----
    cand_indices : (k,) 候选节点行索引（按分数降序）
    cand_weights : (k,) 原 softmax 权重
    scores       : (n_nodes,) 全节点 log-likelihood
    node_ids     : (n_nodes,) 节点名数组，与 scores 行对齐
    lineage_map  : {node_id: lineage_list}
    max_dist     : 允许的最大谱系距离（边数）；<=0 表示关闭过滤

    返回
    ----
    (filtered_indices, filtered_weights)：锚点必定保留；权重对保留候选重新 softmax。
    """
    if max_dist <= 0 or len(cand_indices) <= 1:
        return cand_indices, cand_weights

    anchor_idx = cand_indices[0]
    anchor_lin = lineage_map.get(str(node_ids[anchor_idx]))
    if anchor_lin is None:
        return cand_indices, cand_weights

    keep_mask = np.ones(len(cand_indices), dtype=bool)
    for j, idx in enumerate(cand_indices):
        if j == 0:
            continue  # 锚点必留
        lin = lineage_map.get(str(node_ids[idx]))
        if lin is None:
            continue
        if tree_distance(anchor_lin, lin) > max_dist:
            keep_mask[j] = False

    n_dropped = int((~keep_mask).sum())
    if n_dropped == 0:
        return cand_indices, cand_weights

    filtered_indices = cand_indices[keep_mask]
    filtered_weights = _softmax(scores[filtered_indices])
    logger.debug("拓扑过滤：剔除 %d 个离群候选，保留 %d 个",
                 n_dropped, len(filtered_indices))
    return filtered_indices, filtered_weights


def main(argv=None):
    """命令行自检：构造一组人工候选演示过滤效果。"""
    parser = argparse.ArgumentParser(description="测试候选节点拓扑过滤")
    parser.add_argument("--max-dist", type=int, default=8)
    args = parser.parse_args(argv)

    # 模拟：D4 主候选 + 1 个无关 H 候选
    lineage_map = {
        "D4a": ["MRCA", "L3", "M", "CZ", "D", "D4", "D4a"],
        "D4b": ["MRCA", "L3", "M", "CZ", "D", "D4", "D4b"],
        "H1":  ["MRCA", "L3", "N", "R", "HV", "H", "H1"],
    }
    node_ids = np.array(["D4a", "D4b", "H1"])
    scores = np.array([-10.0, -10.5, -11.0])
    cand_indices = np.array([0, 1, 2])
    cand_weights = _softmax(scores[cand_indices])
    fi, fw = filter_candidates_by_topology(
        cand_indices, cand_weights, scores, node_ids, lineage_map, args.max_dist)
    print("保留候选:", node_ids[fi].tolist())
    print("距离 D4a→D4b:", tree_distance(lineage_map["D4a"], lineage_map["D4b"]))
    print("距离 D4a→H1 :", tree_distance(lineage_map["D4a"], lineage_map["H1"]))
    print("新权重:", fw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
