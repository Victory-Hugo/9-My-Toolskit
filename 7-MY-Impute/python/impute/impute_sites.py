"""
impute/impute_sites.py
对每个位点进行加权投票，输出最佳等位及后验概率。

规则（计划 2.4）：
  - observed 位点 → best=观测值，posterior=1.0，source='observed'
  - unreliable 位点 → best=0(N)，posterior=NaN，source='filtered_unreliable'
  - 其余位点 → 加权投票：P(a|data) ∝ Σ w(h)·1{H[h,pos]==a}，取 argmax
    若候选池全为 N(0) → best=0，posterior=NaN，source='imputed_no_data'
"""

import sys
import argparse
import logging
from pathlib import Path

import numpy as np

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

_INT_TO_BASE = {0: "N", 1: "A", 2: "C", 3: "G", 4: "T"}
_BASE_TO_INT = {"A": 1, "C": 2, "G": 3, "T": 4}


def impute_all_sites(
    observed: dict[int, int],
    unreliable_positions: set[int],
    H: np.ndarray,
    w: np.ndarray,
    site_positions: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """
    对所有 VCF 变异位点做填补决策（向量化）。

    参数
    ----
    observed            : {pos → uint8} 用户观测的碱基编码
    unreliable_positions: 不可靠位点集合（1-based）
    H                   : (n_haps, n_sites) uint8 候选单倍型矩阵
    w                   : (n_haps,) float64 候选权重
    site_positions      : (n_sites,) int32 变异位点 1-based 位置

    返回
    ----
    best_alleles : (n_sites,) uint8 最佳碱基编码
    posteriors   : (n_sites,) float64（observed=1.0，unreliable=NaN，imputed=加权概率）
    sources      : list[str] 每位点来源标签
    """
    n_sites = len(site_positions)
    best_alleles = np.zeros(n_sites, dtype=np.uint8)
    posteriors   = np.full(n_sites, np.nan, dtype=np.float64)
    sources      = [""] * n_sites

    # 预先标记三类位点
    pos_to_idx = {int(p): i for i, p in enumerate(site_positions)}

    # --- observed 位点：直接赋值 ---
    for pos, allele in observed.items():
        idx = pos_to_idx.get(pos)
        if idx is None:
            continue
        best_alleles[idx] = allele
        posteriors[idx]   = 1.0
        sources[idx]      = "observed"

    # --- unreliable 位点：标记为 N ---
    for pos in unreliable_positions:
        idx = pos_to_idx.get(pos)
        if idx is None:
            continue
        if sources[idx] == "observed":
            continue   # observed 优先
        best_alleles[idx] = 0
        posteriors[idx]   = np.nan
        sources[idx]      = "filtered_unreliable"

    # --- imputed 位点：加权投票 ---
    if H.shape[0] > 0:
        # 需要填补的位点：未被标记为 observed / filtered
        impute_mask = np.array(
            [sources[i] == "" for i in range(n_sites)], dtype=bool
        )
        impute_idx = np.where(impute_mask)[0]   # 待填补的列索引

        if len(impute_idx) > 0:
            H_sub = H[:, impute_idx]   # (n_haps, n_impute)

            # 对 ACGT（1-4）各碱基计算加权概率
            allele_probs = np.zeros((4, len(impute_idx)), dtype=np.float64)
            for allele_code in range(1, 5):   # 1=A, 2=C, 3=G, 4=T
                match = (H_sub == allele_code)  # (n_haps, n_impute)
                allele_probs[allele_code - 1] = (w[:, np.newaxis] * match).sum(axis=0)

            total = allele_probs.sum(axis=0)   # (n_impute,)
            has_data = total > 0

            # 归一化
            safe_total = np.where(has_data, total, 1.0)
            allele_probs_norm = allele_probs / safe_total[np.newaxis, :]

            # argmax → 最佳碱基编码（0-based → 1-based: +1）
            best_idx = allele_probs_norm.argmax(axis=0)   # (n_impute,) 0-based
            best_enc = (best_idx + 1).astype(np.uint8)    # 1=A,2=C,3=G,4=T

            for j, col in enumerate(impute_idx):
                if has_data[j]:
                    best_alleles[col] = best_enc[j]
                    posteriors[col]   = allele_probs_norm[best_idx[j], j]
                    sources[col]      = "imputed"
                else:
                    best_alleles[col] = 0
                    posteriors[col]   = np.nan
                    sources[col]      = "imputed_no_data"
    else:
        # 候选池为空，全部 imputed_no_data
        for i in range(n_sites):
            if sources[i] == "":
                sources[i] = "imputed_no_data"

    return best_alleles, posteriors, sources


def main(argv=None):
    parser = argparse.ArgumentParser(description="测试位点填补")
    args = parser.parse_args(argv)

    # 小型手工测试
    H = np.array([[1, 2, 3], [1, 2, 4], [1, 3, 3]], dtype=np.uint8)
    w = np.array([0.5, 0.3, 0.2])
    site_pos = np.array([100, 200, 300], dtype=np.int32)
    observed = {100: 1}
    unreliable = set()

    best, post, src = impute_all_sites(observed, unreliable, H, w, site_pos)
    for i in range(3):
        print(
            f"pos={site_pos[i]:5d}  best={_INT_TO_BASE[best[i]]}  "
            f"posterior={post[i]:.3f}  source={src[i]}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
