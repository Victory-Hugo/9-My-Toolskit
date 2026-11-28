"""
impute/score_nodes.py
对每个树节点计算 log-likelihood 得分。

公式（手册第五节）：
  score[node] = Σ_{pos∈observed, pos 可靠} [
      log(1-ε)  if observed[pos] == ancestral[node, pos_idx]
      log(ε)    otherwise
  ]
  - N（编码 0）的等位不参与打分
  - 不可靠位点（site_mask=False）不参与打分
"""

import sys
import argparse
import logging
from pathlib import Path

import numpy as np

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def score_nodes(
    observed: dict[int, int],
    ancestral: np.ndarray,
    site_positions: np.ndarray,
    site_mask: np.ndarray,
    error_rate: float = 0.005,
    log_priors: "np.ndarray | None" = None,
    site_weights: "np.ndarray | None" = None,
) -> np.ndarray:
    """
    向量化节点打分。

    参数
    ----
    observed       : {1-based rCRS pos → uint8 碱基编码} 用户观测等位字典
    ancestral      : (n_nodes, n_sites) uint8 祖先序列矩阵
    site_positions : (n_sites,) int32，1-based rCRS 位置
    site_mask      : (n_sites,) bool，True=可靠位点
    error_rate     : 单碱基错误率 ε
    log_priors     : (n_nodes,) C1 归一化对数频率先验，None=等先验
    site_weights   : (n_sites,) C2 同塑感知位点权重（与 site_positions 对齐），None=等权

    返回
    ----
    scores : (n_nodes,) float64，log-likelihood（+ 先验）得分
    """
    if not observed:
        n_nodes = ancestral.shape[0]
        return np.zeros(n_nodes, dtype=np.float64)

    log_match    = np.log(1.0 - error_rate)
    log_mismatch = np.log(error_rate)

    # 构建位置 → 列索引映射
    pos_to_idx: dict[int, int] = {int(p): i for i, p in enumerate(site_positions)}

    # 筛选：位置在矩阵中 + 可靠 + 碱基不是 N(0)
    obs_positions = []
    obs_alleles   = []
    for pos, allele in observed.items():
        if allele == 0:
            continue   # N 不参与打分
        idx = pos_to_idx.get(pos)
        if idx is None:
            continue   # 位置不在 VCF 中（monomorphic，所有节点都是 REF）
        if not site_mask[idx]:
            continue   # 不可靠位点
        obs_positions.append(idx)
        obs_alleles.append(allele)

    if not obs_positions:
        n_nodes = ancestral.shape[0]
        return np.zeros(n_nodes, dtype=np.float64)

    obs_idx  = np.array(obs_positions, dtype=np.int32)
    obs_enc  = np.array(obs_alleles, dtype=np.uint8)

    # (n_nodes, n_obs) 子矩阵
    anc_sub = ancestral[:, obs_idx]         # (n_nodes, n_obs)

    # 逐列比较：match → log_match，mismatch → log_mismatch
    # anc_sub[node, obs] == obs_enc[obs] 且 anc_sub 不为 0
    match_mat = (anc_sub == obs_enc[np.newaxis, :]) & (anc_sub != 0)  # (n_nodes, n_obs)

    # 对未分型的祖先位点（0）不加任何惩罚
    obs_in_anc = (anc_sub != 0)   # bool mask：该祖先节点在此位点有碱基
    per_site = (
        match_mat.astype(np.float64) * log_match
        + (~match_mat & obs_in_anc).astype(np.float64) * log_mismatch
    )                                        # (n_nodes, n_obs)

    # C2：同塑感知位点加权（∝ 1/复发度）
    if site_weights is not None:
        w = site_weights[obs_idx]            # (n_obs,) 与 obs_idx 对齐
        per_site = per_site * w[np.newaxis, :]

    result = per_site.sum(axis=1)            # (n_nodes,)

    # C1：加归一化对数频率先验
    if log_priors is not None:
        result = result + log_priors

    return result


def main(argv=None):
    """命令行接口（主要供调试用）"""
    parser = argparse.ArgumentParser(description="测试节点打分")
    parser.add_argument("--panel", required=True, help="面板目录（含 ancestral.npz）")
    args = parser.parse_args(argv)

    panel_dir = Path(args.panel)
    data = np.load(panel_dir / "ancestral.npz", allow_pickle=True)
    ancestral = data["matrix"]
    site_positions = data["site_positions"]

    import pandas as pd
    reliability_df = pd.read_csv(panel_dir / "site_reliability.tsv", sep="\t")
    reliability_df = reliability_df.set_index("pos")

    site_mask = np.array(
        [reliability_df.loc[p, "reliable"] if p in reliability_df.index else True
         for p in site_positions],
        dtype=bool,
    )

    # 示例观测（空）
    observed = {}
    scores = score_nodes(observed, ancestral, site_positions, site_mask)
    logger.info(f"打分形状：{scores.shape}，全零预期：{(scores == 0).all()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
