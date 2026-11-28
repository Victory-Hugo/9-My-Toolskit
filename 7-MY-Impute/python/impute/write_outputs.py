"""
impute/write_outputs.py
将填补结果写入五类输出文件：
  - imputed.fasta
  - imputed.vcf
  - posterior.tsv
  - haplogroup_report.tsv
  - qc_report.json
"""

import sys
import json
import argparse
import logging
from pathlib import Path

import numpy as np
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

_INT_TO_BASE = {0: "N", 1: "A", 2: "C", 3: "G", 4: "T"}


def _load_rcrs(rcrs_fasta: str | Path) -> np.ndarray:
    """
    读取 rCRS fasta，返回 (16569,) uint8 碱基编码数组（1-based 索引，下标 0 不用）。
    实际存储为 [0..16568]，pos 映射为 array[pos-1]。
    """
    _BASE_TO_INT = {"A": 1, "C": 2, "G": 3, "T": 4}
    seq = ""
    with open(rcrs_fasta) as fh:
        for line in fh:
            if not line.startswith(">"):
                seq += line.strip().upper()
    assert len(seq) == 16569, f"rCRS 序列长度异常：{len(seq)}，预期 16569"
    arr = np.array([_BASE_TO_INT.get(b, 0) for b in seq], dtype=np.uint8)
    return arr


def write_fasta(
    sample_id: str,
    best_alleles: np.ndarray,
    site_positions: np.ndarray,
    rcrs_fasta: str | Path,
    out_dir: Path,
) -> None:
    """
    输出填补后的完整 mtDNA FASTA（16569 bp）。
    非变异位点使用 rCRS 参考序列；变异位点用 best_alleles 覆盖。
    """
    rcrs_arr = _load_rcrs(rcrs_fasta)
    full_seq = rcrs_arr.copy()

    # 用填补结果覆盖变异位点
    for i, pos in enumerate(site_positions):
        allele_enc = best_alleles[i]
        if allele_enc != 0:   # 0(N) 保留 rCRS 参考或输出 N
            full_seq[pos - 1] = allele_enc
        else:
            full_seq[pos - 1] = 0  # 明确标记为 N

    seq_str = "".join(_INT_TO_BASE[b] for b in full_seq)

    out_path = out_dir / "imputed.fasta"
    with open(out_path, "w") as fh:
        fh.write(f">{sample_id}_imputed\n")
        # 每行 60 bp
        for i in range(0, len(seq_str), 60):
            fh.write(seq_str[i:i + 60] + "\n")
    logger.info(f"FASTA written: {out_path}")


def write_vcf(
    sample_id: str,
    best_alleles: np.ndarray,
    posteriors: np.ndarray,
    sources: list[str],
    site_positions: np.ndarray,
    ref_bases: np.ndarray,
    out_dir: Path,
    min_posterior_vcf: float = 0.0,
) -> None:
    """
    输出 imputed VCF（与 rCRS 不同的位点）。

    min_posterior_vcf 用于控制 ALT 报告阈值；低于该阈值的 ALT 不写入 VCF，
    下游 masked-only 评估会等价视为 REF。
    """
    out_path = out_dir / "imputed.vcf"
    with open(out_path, "w") as fh:
        # VCF 表头
        fh.write("##fileformat=VCFv4.2\n")
        fh.write("##reference=rCRS\n")
        fh.write(f'##INFO=<ID=SOURCE,Number=1,Type=String,Description="Imputation source">\n')
        fh.write(f'##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n')
        fh.write(f'##FORMAT=<ID=GP,Number=1,Type=Float,Description="Genotype posterior probability">\n')
        fh.write(f"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{sample_id}\n")

        for i, pos in enumerate(site_positions):
            ref_enc = ref_bases[i]
            alt_enc = best_alleles[i]

            if alt_enc == 0 or alt_enc == ref_enc:
                continue   # 与 REF 相同或为 N，不写入 VCF
            if sources[i] == "filtered_unreliable":
                continue   # 不可靠位点不写入

            ref_base = _INT_TO_BASE[ref_enc]
            alt_base = _INT_TO_BASE[alt_enc]
            post = posteriors[i]
            if min_posterior_vcf > 0 and (np.isnan(post) or post < min_posterior_vcf):
                continue
            post_str = f"{post:.4f}" if not np.isnan(post) else "."
            src = sources[i]

            fh.write(
                f"chrM\t{pos}\t.\t{ref_base}\t{alt_base}\t.\tPASS\t"
                f"SOURCE={src}\tGT:GP\t1/1:{post_str}\n"
            )
    logger.info(f"VCF written: {out_path}")


def write_posterior_table(
    best_alleles: np.ndarray,
    posteriors: np.ndarray,
    sources: list[str],
    site_positions: np.ndarray,
    out_dir: Path,
) -> None:
    """输出位点级 posterior 表"""
    df = pd.DataFrame({
        "pos": site_positions,
        "imputed_base": [_INT_TO_BASE[b] for b in best_alleles],
        "posterior": posteriors,
        "source": sources,
    })
    out_path = out_dir / "posterior.tsv"
    df.to_csv(out_path, sep="\t", index=False)
    logger.info(f"Posterior table written: {out_path}")


def write_haplogroup_report(
    candidate_indices: np.ndarray,
    candidate_weights: np.ndarray,
    scores: np.ndarray,
    node_ids: np.ndarray,
    descendant_index: dict[str, list[str]],
    out_dir: Path,
) -> None:
    """输出单倍群报告"""
    records = []
    for cand_i, node_weight in zip(candidate_indices, candidate_weights):
        nid = str(node_ids[cand_i])
        n_samples = len(descendant_index.get(nid, []))
        records.append({
            "node_id": nid,
            "log_likelihood": float(scores[cand_i]),
            "posterior_weight": float(node_weight),
            "n_samples_in_subtree": n_samples,
        })
    df = pd.DataFrame(records)
    out_path = out_dir / "haplogroup_report.tsv"
    df.to_csv(out_path, sep="\t", index=False)
    logger.info(f"Haplogroup report written: {out_path}")


QC_VERSION = "v2_site_localization"


def _finite(values: np.ndarray) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    return arr[np.isfinite(arr)]


def _macro_haplogroup(node_id: str) -> str:
    node = str(node_id).strip()
    return node[:1].upper() if node else ""


def _meso_haplogroup(node_id: str) -> str:
    """
    粗略提取 mtDNA 中层单倍群：首字母/字母串 + 后续数字。
    例如 A2f1a -> A2, M7b1 -> M7, H1a -> H1。
    """
    node = str(node_id).strip().upper()
    if not node:
        return ""
    prefix = []
    seen_digit = False
    for char in node:
        if char.isalpha() and not seen_digit:
            prefix.append(char)
        elif char.isdigit():
            prefix.append(char)
            seen_digit = True
        else:
            break
    return "".join(prefix) or node[:1]


def _shared_prefix(values: list[str]) -> bool:
    clean = [v for v in values if v]
    return bool(clean) and len(set(clean)) == 1


def _normalize_candidate_weights(
    candidate_weights: np.ndarray | None,
    candidate_count: int,
) -> np.ndarray:
    if candidate_count <= 0:
        return np.array([], dtype=float)
    if candidate_weights is None:
        return np.full(candidate_count, 1.0 / candidate_count, dtype=float)
    weights = _finite(np.asarray(candidate_weights, dtype=float))
    if len(weights) == 0:
        return np.full(candidate_count, 1.0 / candidate_count, dtype=float)
    weights = weights[:candidate_count]
    total = float(weights.sum())
    if total <= 0:
        return np.full(len(weights), 1.0 / len(weights), dtype=float)
    return weights / total


def _site_quality(
    posteriors: np.ndarray,
    sources: list[str] | np.ndarray | None,
) -> tuple[float, float, float]:
    post_arr = np.asarray(posteriors, dtype=float)
    if sources is None:
        mask = np.isfinite(post_arr)
    else:
        src_arr = np.asarray(sources)
        mask = (src_arr == "imputed") & np.isfinite(post_arr)
    imp_posteriors = post_arr[mask]
    if len(imp_posteriors) == 0:
        return 1.0, 1.0, 1.0

    mean_imputed = float(imp_posteriors.mean())
    high_conf = float((imp_posteriors >= 0.9).mean())
    site_score = float(np.clip(0.5 * mean_imputed + 0.5 * high_conf, 0.0, 1.0))
    return site_score, mean_imputed, high_conf


def _localization_quality(
    candidate_weights: np.ndarray,
    candidate_node_ids: np.ndarray | list[str] | None,
) -> tuple[float, float, float, bool, bool]:
    if len(candidate_weights) == 0:
        return 0.0, 0.0, 0.0, False, False

    top_weight = float(candidate_weights.max())
    effective_count = float(1.0 / np.square(candidate_weights).sum())
    node_ids = [str(x) for x in candidate_node_ids] if candidate_node_ids is not None else []
    shared_meso = _shared_prefix([_meso_haplogroup(nid) for nid in node_ids])
    shared_macro = _shared_prefix([_macro_haplogroup(nid) for nid in node_ids])

    concentration = float(np.clip(1.0 / effective_count, 0.0, 1.0))
    score = 0.65 * top_weight + 0.35 * concentration

    if top_weight >= 0.9 and effective_count <= 1.5:
        score = max(score, 0.9)
    elif shared_meso and top_weight >= 0.4:
        score = max(score, 0.72)
    elif shared_macro and top_weight >= 0.3:
        score = max(score, 0.45)

    if not shared_macro and top_weight < 0.6:
        score = min(score, 0.35)

    return float(np.clip(score, 0.0, 1.0)), top_weight, effective_count, shared_meso, shared_macro


def compute_quality_metrics(
    n_observed: int,
    n_imputed: int,
    posteriors: np.ndarray,
    sources: list[str] | np.ndarray | None,
    candidate_weights: np.ndarray | None,
    candidate_node_ids: np.ndarray | list[str] | None,
    quality_thresholds: dict,
    top_likelihood_gap: float | None = None,
) -> dict:
    """
    计算 v2 QC 指标。

    site_quality_score 只评价 source=="imputed" 位点的 posterior，包括
    posterior==1.0 的位点。localization_score 评价候选节点 posterior 分布和
    候选 node_id 的共享中层/宏观祖先。typed_fraction 仅作为报告字段。
    """
    candidate_count = 0 if candidate_node_ids is None else len(candidate_node_ids)
    if candidate_count == 0:
        typed_fraction = n_observed / (n_observed + n_imputed) if (n_observed + n_imputed) > 0 else 0.0
        return {
            "qc_version": QC_VERSION,
            "quality_score": 0.0,
            "quality_level": "D",
            "site_quality_score": 0.0,
            "localization_score": 0.0,
            "typed_fraction": float(typed_fraction),
            "mean_imputed_posterior": 0.0,
            "high_confidence_imputed_fraction": 0.0,
            "top_candidate_weight": 0.0,
            "effective_candidate_count": 0.0,
            "candidate_shared_meso": False,
            "candidate_shared_macro": False,
            "top_likelihood_gap": 0.0 if top_likelihood_gap is None else float(top_likelihood_gap),
        }

    weights = _normalize_candidate_weights(candidate_weights, candidate_count)
    site_score, mean_imputed, high_conf = _site_quality(posteriors, sources)
    loc_score, top_weight, effective_count, shared_meso, shared_macro = _localization_quality(
        weights, candidate_node_ids
    )

    total_typed = n_observed + n_imputed
    typed_fraction = n_observed / total_typed if total_typed > 0 else 0.0
    quality_score = float(min(site_score, loc_score))

    a_threshold = quality_thresholds.get("A", 0.9)
    b_threshold = quality_thresholds.get("B", 0.7)
    c_threshold = quality_thresholds.get("C", 0.4)

    if site_score < c_threshold or loc_score < c_threshold:
        level = "D"
    elif site_score >= a_threshold and loc_score >= a_threshold:
        level = "A"
    elif site_score >= 0.85 and loc_score >= b_threshold:
        level = "B"
    elif site_score >= c_threshold and loc_score >= c_threshold:
        level = "C"
    else:
        level = "D"

    return {
        "qc_version": QC_VERSION,
        "quality_score": quality_score,
        "quality_level": level,
        "site_quality_score": float(site_score),
        "localization_score": float(loc_score),
        "typed_fraction": float(typed_fraction),
        "mean_imputed_posterior": float(mean_imputed),
        "high_confidence_imputed_fraction": float(high_conf),
        "top_candidate_weight": float(top_weight),
        "effective_candidate_count": float(effective_count),
        "candidate_shared_meso": bool(shared_meso),
        "candidate_shared_macro": bool(shared_macro),
        "top_likelihood_gap": 0.0 if top_likelihood_gap is None else float(top_likelihood_gap),
    }


def compute_quality_level(
    n_observed: int,
    n_imputed: int,
    candidate_count: int,
    top_likelihood_gap: float,
    posteriors: np.ndarray,
    quality_thresholds: dict,
) -> tuple[str, float]:
    """兼容旧调用接口，返回 quality_level 和 quality_score。"""
    metrics = compute_quality_metrics(
        n_observed=n_observed,
        n_imputed=n_imputed,
        posteriors=posteriors,
        sources=None,
        candidate_weights=None,
        candidate_node_ids=[f"candidate_{i}" for i in range(candidate_count)],
        quality_thresholds=quality_thresholds,
        top_likelihood_gap=top_likelihood_gap,
    )
    return metrics["quality_level"], metrics["quality_score"]


def write_qc_report(
    sample_id: str,
    sources: list[str],
    candidate_indices: np.ndarray,
    candidate_weights: np.ndarray,
    scores: np.ndarray,
    node_ids: np.ndarray,
    posteriors: np.ndarray,
    quality_thresholds: dict,
    out_dir: Path,
) -> None:
    """输出 QC 报告 JSON"""
    src_arr = np.array(sources)
    n_observed   = int((src_arr == "observed").sum())
    n_imputed    = int((src_arr == "imputed").sum())
    n_filtered   = int((src_arr == "filtered_unreliable").sum())
    n_no_data    = int((src_arr == "imputed_no_data").sum())
    n_unreliable_obs = 0  # 观测位点中不可靠的（在此流程中已被 observed 覆盖）

    # top likelihood gap（最高分 - 第二高分）
    if len(candidate_indices) >= 2:
        sorted_scores = np.sort(scores[candidate_indices])[::-1]
        top_gap = float(sorted_scores[0] - sorted_scores[1])
    elif len(candidate_indices) == 1:
        top_gap = float("inf")
    else:
        top_gap = 0.0

    candidate_node_ids = np.array([str(node_ids[i]) for i in candidate_indices], dtype=object)
    metrics = compute_quality_metrics(
        n_observed=n_observed,
        n_imputed=n_imputed,
        posteriors=posteriors,
        sources=sources,
        candidate_weights=candidate_weights,
        candidate_node_ids=candidate_node_ids,
        quality_thresholds=quality_thresholds,
        top_likelihood_gap=top_gap,
    )

    report = {
        "sample_id": sample_id,
        "n_observed": n_observed,
        "n_unreliable_observed": n_unreliable_obs,
        "n_imputed": n_imputed,
        "n_filtered_unreliable": n_filtered,
        "n_imputed_no_data": n_no_data,
        "candidate_count": len(candidate_indices),
    }
    report.update(metrics)

    out_path = out_dir / "qc_report.json"
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    logger.info(
        f"QC report written: {out_path}, level={metrics['quality_level']}, "
        f"score={metrics['quality_score']:.3f}"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="test output writing")
    args = parser.parse_args(argv)
    logger.info("write_outputs module loaded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
