"""
impute/collect_haplotypes.py
收集候选子树内的参考单倍型池。

权重方案（手册第六节 / 计划 2.3）：
  对每个候选节点 c：
    取 descendant_index[c].sample_ids 对应的 sample_genotypes 行
    + 该节点自身的祖先序列行
  单个候选节点 c 贡献的权重 = w_c（softmax 权重）
  节点内各单倍型均分该权重：weight(h) = w_c / n_h(c)

懒加载优化：
  sample_matrix 接受 numpy ndarray 或 h5py.Dataset；
  所有候选节点的后代样本行索引先汇总，再做一次批量读取，
  避免逐行触发 HDF5 I/O。
"""

import sys
import argparse
import logging
from pathlib import Path

import numpy as np
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def _build_sample_lookup(
    sample_ids: np.ndarray,
) -> dict[str, int]:
    """样本 ID → 行索引快速查找字典"""
    return {str(sid): i for i, sid in enumerate(sample_ids)}


def collect_haplotypes(
    candidate_indices: np.ndarray,
    candidate_weights: np.ndarray,
    node_ids: np.ndarray,
    anc_matrix: np.ndarray,
    sample_ids: np.ndarray,
    sample_matrix,                           # np.ndarray 或 h5py.Dataset（懒加载）
    descendant_index: dict[str, list[str]],
    exclude_sample_ids: set[str] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """
    收集候选单倍型矩阵及权重向量。

    参数
    ----
    candidate_indices  : (k,) int，候选节点行索引（对应 anc_matrix 行）
    candidate_weights  : (k,) float64，各候选节点 softmax 权重
    node_ids           : (n_nodes,) str，祖先矩阵行 → 节点 ID
    anc_matrix         : (n_nodes, n_sites) uint8，祖先序列矩阵
    sample_ids         : (n_samples,) str，样本矩阵行 → 样本 ID
    sample_matrix      : (n_samples, n_sites) uint8，numpy 数组或 h5py.Dataset
    descendant_index   : {node_id → list[sample_id]}
    exclude_sample_ids : hold-out 验证时排除被测样本，防止数据泄漏；
                         为 None 时行为与原来完全相同（向后兼容）

    返回
    ----
    H : (n_haps, n_sites) uint8，候选单倍型矩阵
    w : (n_haps,) float64，权重向量（归一化）
    """
    sample_lookup = _build_sample_lookup(sample_ids)
    n_sites = anc_matrix.shape[1]

    # --- 第一遍：收集所有需要读取的样本行索引和对应权重 ---
    # node_to_rows：每个候选节点的 (valid_sample_row_indices, per_hap_weight, anc_row)
    node_to_info = []
    all_sample_row_indices = []   # 所有需要读取的样本行（可能重复，后续去重）

    for cand_row, node_weight in zip(candidate_indices, candidate_weights):
        node_id = str(node_ids[cand_row])
        desc_sample_ids = descendant_index.get(node_id, [])

        valid_rows = []
        for sid in desc_sample_ids:
            # hold-out 验证时排除被测样本，防止数据泄漏
            if exclude_sample_ids is not None and sid in exclude_sample_ids:
                continue
            row_idx = sample_lookup.get(sid)
            if row_idx is not None:
                valid_rows.append(row_idx)
                all_sample_row_indices.append(row_idx)

        n_haps_this = len(valid_rows) + 1    # +1 祖先序列
        per_hap_weight = node_weight / n_haps_this
        node_to_info.append((valid_rows, per_hap_weight, int(cand_row)))

    if not node_to_info:
        logger.warning("Candidate pool is empty; returning an empty matrix")
        return np.zeros((0, n_sites), dtype=np.uint8), np.array([], dtype=np.float64)

    # --- 第二遍：批量读取所有需要的样本行（一次 I/O，对 h5py 友好）---
    unique_rows = sorted(set(all_sample_row_indices))
    if unique_rows:
        # h5py 要求排序索引；numpy 数组也支持列表索引
        batch = sample_matrix[unique_rows, :]           # (n_unique, n_sites)
        if not isinstance(batch, np.ndarray):
            batch = np.array(batch, dtype=np.uint8)     # h5py Dataset → ndarray
        row_to_batch_idx = {r: i for i, r in enumerate(unique_rows)}
    else:
        batch = np.zeros((0, n_sites), dtype=np.uint8)
        row_to_batch_idx = {}

    # --- 第三遍：按节点组装单倍型矩阵和权重 ---
    hap_rows: list[np.ndarray] = []
    hap_weights: list[float] = []

    for valid_rows, per_hap_weight, anc_row in node_to_info:
        for row_idx in valid_rows:
            hap_rows.append(batch[row_to_batch_idx[row_idx]])
            hap_weights.append(per_hap_weight)
        # 祖先序列
        hap_rows.append(anc_matrix[anc_row])
        hap_weights.append(per_hap_weight)

    H = np.stack(hap_rows, axis=0)
    w = np.array(hap_weights, dtype=np.float64)
    w /= w.sum()

    logger.debug(f"候选单倍型数：{len(H)}（候选节点 {len(candidate_indices)} 个，批量读取 {len(unique_rows)} 行）")
    return H, w


def collect_haplotypes_anc_only(
    candidate_indices: np.ndarray,
    candidate_weights: np.ndarray,
    anc_matrix: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Route B（祖先序列边缘化）：每个候选节点仅贡献其祖先序列，权重直接为 softmax 权重。

    P(ALT@p) = Σ_node w(node) · [anc(node, p) == ALT]

    定位不确定时多候选节点权重分散 → 摊薄到 REF（保守）；
    候选共识 → 高后验。无 HDF5 I/O。
    """
    if len(candidate_indices) == 0:
        n_sites = anc_matrix.shape[1]
        return np.zeros((0, n_sites), dtype=np.uint8), np.array([], dtype=np.float64)

    H = anc_matrix[candidate_indices, :]   # (k, n_sites)
    w = candidate_weights.copy().astype(np.float64)
    w /= w.sum()
    return H, w


def load_descendant_index(parquet_path: str | Path) -> dict[str, list[str]]:
    """从 parquet 文件加载后代索引到字典"""
    df = pd.read_parquet(parquet_path)
    result = {}
    for _, row in df.iterrows():
        result[row["node_id"]] = list(row["sample_ids"]) if row["sample_ids"] is not None else []
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="调试候选单倍型收集")
    parser.add_argument("--panel", required=True, help="面板目录")
    args = parser.parse_args(argv)

    panel_dir = Path(args.panel)
    anc_data = np.load(panel_dir / "ancestral.npz", allow_pickle=True)
    anc_matrix = anc_data["matrix"]
    node_ids = anc_data["node_ids"]

    import h5py

    sample_h5 = h5py.File(panel_dir / "sample_genotypes.h5", "r")
    sample_matrix = sample_h5["matrix"]
    sample_ids = sample_h5["sample_ids"][:].astype(str)

    desc_index = load_descendant_index(panel_dir / "descendant_index.parquet")

    # 用前 3 个节点作为候选
    candidate_indices = np.array([0, 1, 2])
    candidate_weights = np.array([0.5, 0.3, 0.2])

    H, w = collect_haplotypes(
        candidate_indices, candidate_weights,
        node_ids, anc_matrix, sample_ids, sample_matrix, desc_index,
    )
    sample_h5.close()
    print(f"候选矩阵形状：{H.shape}，权重和：{w.sum():.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
