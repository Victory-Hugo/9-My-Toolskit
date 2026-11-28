"""
panel/extract_ancestral.py
从 VCF 提取 Haplogroup_* 祖先序列，构建基因型矩阵。

存储设计：
  - 仅存储 VCF 中出现的变异位点（SNV + indel），不存储全 16569 列。
  - site_positions: 1-based rCRS 位置数组（VCF 中所有 POS）。
  - matrix: (n_nodes, n_sites) uint8。
    编码：A=1, C=2, G=3, T=4, N=0（缺失/未分型）。
    多碱基等位取 ALT[0] 的首个碱基（用于 SNV 打分）。
  - 对于 indel 位点，ref 和 alt 均取首个碱基用于打分。
"""

import sys
import argparse
import logging
from pathlib import Path

import numpy as np
import pysam
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# 碱基编码映射
_BASE_TO_INT: dict[str, int] = {"A": 1, "C": 2, "G": 3, "T": 4}
_INT_TO_BASE: dict[int, str] = {0: "N", 1: "A", 2: "C", 3: "G", 4: "T"}


def _encode_base(base: str) -> int:
    """碱基字符 → uint8 编码；非 ACGT 返回 0（N）"""
    if base is None:
        return 0
    return _BASE_TO_INT.get(base[0].upper(), 0)


def extract_ancestral_matrix(
    vcf_path: str | Path,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    从 VCF 提取所有 Haplogroup_* 样本的基因型矩阵。

    返回
    ----
    matrix        : (n_nodes, n_sites) uint8
    node_ids      : (n_nodes,) str，祖先序列名（去掉 Haplogroup_ 前缀）
    site_positions: (n_sites,) int32，1-based rCRS 位置
    ref_bases     : (n_sites,) uint8，rCRS 参考碱基编码
    """
    vcf_path = Path(vcf_path)
    logger.info(f"打开 VCF：{vcf_path}")

    vcf = pysam.VariantFile(str(vcf_path))
    all_samples = list(vcf.header.samples)

    # 仅保留 Haplogroup_* 列
    anc_samples = [s for s in all_samples if s.startswith("Haplogroup_")]
    logger.info(f"祖先序列数：{len(anc_samples)}")

    # 去掉前缀，获取节点 ID（与 phylotree JSON key 对应）
    node_ids = np.array(
        [s.replace("Haplogroup_", "") for s in anc_samples], dtype=object
    )
    n_nodes = len(node_ids)
    anc_idx = [all_samples.index(s) for s in anc_samples]

    # 第一轮：收集所有变异位点
    logger.info("第一轮扫描：收集变异位点...")
    site_positions = []
    ref_bases_enc = []

    for rec in vcf:
        site_positions.append(rec.pos)    # rec.pos 为 1-based
        ref_bases_enc.append(_encode_base(rec.ref))

    n_sites = len(site_positions)
    site_positions = np.array(site_positions, dtype=np.int32)
    ref_bases = np.array(ref_bases_enc, dtype=np.uint8)
    logger.info(f"变异位点数：{n_sites}")

    # 预分配矩阵，默认填 REF（0 表示与 REF 相同的意义由调用方自行处理）
    # 此处先填 0（未分型 N），遍历 VCF 时覆盖实际值
    matrix = np.zeros((n_nodes, n_sites), dtype=np.uint8)

    # 第二轮：填充基因型
    logger.info("第二轮扫描：填充基因型矩阵（可能耗时较长）...")
    vcf.reset()

    for site_i, rec in enumerate(vcf):
        if site_i % 1000 == 0:
            logger.info(f"  处理位点 {site_i}/{n_sites}...")

        ref_enc = _encode_base(rec.ref)
        # 构建 allele 编码列表：索引 0 = REF，1+ = ALT
        allele_encs = [ref_enc]
        if rec.alts:
            for alt in rec.alts:
                allele_encs.append(_encode_base(alt))

        for node_i, sample_name in enumerate(anc_samples):
            samp = rec.samples[sample_name]
            gt = samp["GT"]
            if gt is None or gt == (None, None):
                # 缺失 → 填 REF（祖先序列理论上不缺失，但防御性处理）
                matrix[node_i, site_i] = ref_enc
            else:
                allele_idx = gt[0]  # 单倍体 / 纯合体取第一个
                if allele_idx is None:
                    matrix[node_i, site_i] = ref_enc
                elif allele_idx < len(allele_encs):
                    matrix[node_i, site_i] = allele_encs[allele_idx]
                else:
                    matrix[node_i, site_i] = 0  # 意外情况 → N

    vcf.close()
    logger.info("祖先序列矩阵构建完成")
    return matrix, node_ids, site_positions, ref_bases


def save_ancestral_matrix(
    matrix: np.ndarray,
    node_ids: np.ndarray,
    site_positions: np.ndarray,
    ref_bases: np.ndarray,
    out_dir: str | Path,
) -> Path:
    """保存祖先序列矩阵到 npz 文件"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "ancestral.npz"
    np.savez_compressed(
        out_path,
        matrix=matrix,
        node_ids=node_ids,
        site_positions=site_positions,
        ref_bases=ref_bases,
    )
    logger.info(
        f"祖先序列矩阵已保存：{out_path}，形状 {matrix.shape}，"
        f"节点数 {len(node_ids)}，位点数 {len(site_positions)}"
    )
    return out_path


def validate_against_nodes(node_ids: np.ndarray, nodes_parquet: str | Path) -> bool:
    """
    自检：矩阵中的 node_ids 是否与节点表完全一致。
    """
    nodes_df = pd.read_parquet(nodes_parquet)
    expected_ids = set(nodes_df["node_id"].tolist())
    actual_ids = set(node_ids.tolist())

    missing = expected_ids - actual_ids
    extra = actual_ids - expected_ids

    if missing:
        logger.warning(f"节点表中存在但祖先矩阵缺少的节点（{len(missing)} 个）：{list(missing)[:5]}")
    if extra:
        logger.warning(f"祖先矩阵中多余的节点（{len(extra)} 个）：{list(extra)[:5]}")

    ok = not missing and not extra
    if ok:
        logger.info("自检通过：节点表与祖先序列矩阵完全一致")
    return ok


def main(argv=None):
    parser = argparse.ArgumentParser(description="提取祖先序列矩阵 ancestral.npz")
    parser.add_argument("--vcf", required=True, help="merged VCF 路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--nodes", default=None, help="nodes.parquet 路径（用于自检）")
    args = parser.parse_args(argv)

    matrix, node_ids, site_positions, ref_bases = extract_ancestral_matrix(args.vcf)
    save_ancestral_matrix(matrix, node_ids, site_positions, ref_bases, args.out)

    if args.nodes:
        validate_against_nodes(node_ids, args.nodes)

    return 0


if __name__ == "__main__":
    sys.exit(main())
