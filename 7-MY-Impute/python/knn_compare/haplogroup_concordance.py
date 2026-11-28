"""
knn_compare/haplogroup_concordance.py
C3 评估：按可分辨层级（full/meso/macro/unresolved）的单倍群 concordance。

读取 imputed_dir 下各样本的 haplogroup_report.tsv + qc_report.json，
对照 samples.parquet 中的真实单倍群，计算各层级 concordance 与校准数据。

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


# ── 单倍群名称解析 ──────────────────────────────────────────────────────────

def _macro_haplogroup(node_id: str) -> str:
    node = str(node_id).strip()
    return node[:1].upper() if node else ""


def _meso_haplogroup(node_id: str) -> str:
    """提取中层单倍群（字母前缀 + 第一数字段）。例：A2f1a → A2，M7b1 → M7。"""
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


# ── C3 分辨层级判定 ──────────────────────────────────────────────────────────

def resolve_level(qc: dict, threshold_full: float = 0.8) -> str:
    """
    根据 qc_report.json 的字段判断分辨层级。

    full      : top_candidate_weight >= threshold_full（信心足够高）
    meso      : 候选节点共享中层单倍群（candidate_shared_meso=True）
    macro     : 候选节点共享宏单倍群（candidate_shared_macro=True）
    unresolved: 候选节点跨宏单倍群，无法置位
    """
    top_w = float(qc.get("top_candidate_weight", 0.0))
    shared_meso = bool(qc.get("candidate_shared_meso", False))
    shared_macro = bool(qc.get("candidate_shared_macro", False))

    if top_w >= threshold_full:
        return "full"
    if shared_meso:
        return "meso"
    if shared_macro:
        return "macro"
    return "unresolved"


def resolved_node_at_level(top_node: str, level: str) -> str:
    """将 top-1 候选节点 ID 截断到对应层级。"""
    if level == "full":
        return top_node
    if level == "meso":
        return _meso_haplogroup(top_node)
    if level == "macro":
        return _macro_haplogroup(top_node)
    return ""  # unresolved


# ── Concordance 判定 ──────────────────────────────────────────────────────────

def check_concordance_at_level(
    pred: str, true: str, level: str
) -> bool | None:
    """
    判断预测是否在给定层级与真实单倍群一致。
    unresolved 返回 None（弃权，不计入 concordance）。

    full  : true 以 pred 为前缀，或 pred 以 true 为前缀（互为祖先/后代）
    meso  : 两者 _meso_haplogroup 一致
    macro : 两者 _macro_haplogroup 一致
    """
    if level == "unresolved" or not pred or not true:
        return None
    if level == "macro":
        return _macro_haplogroup(pred) == _macro_haplogroup(true)
    if level == "meso":
        return _meso_haplogroup(pred) == _meso_haplogroup(true)
    # full: 使用字符串前缀关系（祖先/后代）
    return true.startswith(pred) or pred.startswith(true)


# ── 每样本处理 ──────────────────────────────────────────────────────────────

def process_sample(
    sample_dir: Path,
    truth_haplo: str,
    coverage: float,
    threshold_full: float = 0.8,
) -> dict | None:
    """读取单样本结果，返回 concordance 行。"""
    qc_path = sample_dir / "qc_report.json"
    hap_path = sample_dir / "haplogroup_report.tsv"

    if not qc_path.exists() or not hap_path.exists():
        return None

    try:
        qc = json.loads(qc_path.read_text())
        hap_df = pd.read_csv(hap_path, sep="\t")
    except Exception as e:
        logger.warning(f"读取失败：{sample_dir}：{e}")
        return None

    if hap_df.empty:
        return None

    top_node = str(hap_df.iloc[0]["node_id"])
    top_weight = float(hap_df.iloc[0]["posterior_weight"])

    level = resolve_level(qc, threshold_full)
    pred_at_level = resolved_node_at_level(top_node, level)

    concordance = check_concordance_at_level(pred_at_level, truth_haplo, level)

    # 在所有层级上都计算 concordance，供分析用
    macro_conc = check_concordance_at_level(
        _macro_haplogroup(top_node), truth_haplo, "macro"
    )
    meso_conc = check_concordance_at_level(
        _meso_haplogroup(top_node), truth_haplo, "meso"
    )
    full_conc = check_concordance_at_level(top_node, truth_haplo, "full")

    return {
        "sample_id":         qc.get("sample_id", sample_dir.name),
        "coverage":          coverage,
        "resolved_level":    level,
        "pred_node_top1":    top_node,
        "pred_at_level":     pred_at_level,
        "true_haplogroup":   truth_haplo,
        "placement_posterior": top_weight,
        "top_candidate_weight": qc.get("top_candidate_weight", top_weight),
        "concordance":       concordance,     # None = 弃权
        "macro_concordant":  macro_conc,
        "meso_concordant":   meso_conc,
        "full_concordant":   full_conc,
        "quality_level":     qc.get("quality_level", ""),
        "candidate_count":   qc.get("candidate_count", 0),
    }


# ── 主计算逻辑 ──────────────────────────────────────────────────────────────

def compute_concordance(
    imputed_dirs: list[Path],
    coverages: list[float],
    samples_df: pd.DataFrame,
    threshold_full: float = 0.8,
) -> pd.DataFrame:
    """
    对多个 imputed 目录（各对应一个覆盖率）计算 concordance。

    imputed_dirs[i] 对应 coverages[i]。
    """
    truth_lookup: dict[str, str] = dict(
        zip(samples_df["sample_id"].astype(str),
            samples_df["haplogroup"].astype(str))
    )

    rows = []
    for imputed_dir, coverage in zip(imputed_dirs, coverages):
        imputed_dir = Path(imputed_dir)
        if not imputed_dir.exists():
            logger.warning(f"目录不存在，跳过：{imputed_dir}")
            continue
        sample_dirs = sorted(d for d in imputed_dir.iterdir() if d.is_dir())
        logger.info(f"处理覆盖率 {coverage}：{imputed_dir}（{len(sample_dirs)} 样本）")

        for sd in sample_dirs:
            truth_haplo = truth_lookup.get(sd.name)
            if truth_haplo is None:
                logger.debug(f"  样本 {sd.name} 不在 samples.parquet，跳过")
                continue
            row = process_sample(sd, truth_haplo, coverage, threshold_full)
            if row is not None:
                rows.append(row)

    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows)


def summarize_concordance(df: pd.DataFrame) -> pd.DataFrame:
    """
    按 coverage × resolved_level 汇总：样本数、concordance 率、弃权率。
    """
    rows = []
    for cov, cov_df in df.groupby("coverage"):
        total = len(cov_df)
        for level in ["full", "meso", "macro", "unresolved"]:
            sub = cov_df[cov_df["resolved_level"] == level]
            n = len(sub)
            pct = 100.0 * n / total if total > 0 else 0.0

            if level == "unresolved":
                conc = float("nan")
            else:
                valid = sub["concordance"].dropna()
                conc = 100.0 * valid.mean() if len(valid) > 0 else float("nan")

            rows.append({
                "coverage":        cov,
                "resolved_level":  level,
                "n_samples":       n,
                "pct_of_total":    pct,
                "concordance_pct": conc,
            })

        # 汇总行：非弃权样本的整体 concordance（按 claimed level）
        resolved = cov_df[cov_df["resolved_level"] != "unresolved"]
        n_resolved = len(resolved)
        pct_resolved = 100.0 * n_resolved / total if total > 0 else 0.0
        valid_conc = resolved["concordance"].dropna()
        conc_resolved = 100.0 * valid_conc.mean() if len(valid_conc) > 0 else float("nan")

        # 对比：top-1 宏单倍群在全部样本上的精度（含弃权样本）
        macro_all = cov_df["macro_concordant"].dropna()
        macro_rate = 100.0 * macro_all.mean() if len(macro_all) > 0 else float("nan")

        rows.append({
            "coverage":        cov,
            "resolved_level":  "ALL_RESOLVED",
            "n_samples":       n_resolved,
            "pct_of_total":    pct_resolved,
            "concordance_pct": conc_resolved,
        })
        rows.append({
            "coverage":        cov,
            "resolved_level":  "TOP1_MACRO_ALL",
            "n_samples":       total,
            "pct_of_total":    100.0,
            "concordance_pct": macro_rate,
        })

    return pd.DataFrame(rows)


# ── CLI ────────────────────────────────────────────────────────────────────

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="C3 单倍群分辨层级 concordance 评估"
    )
    parser.add_argument(
        "--imputed-dirs", nargs="+", required=True,
        help="各覆盖率对应的填补结果根目录（顺序与 --coverage 对应）",
    )
    parser.add_argument(
        "--coverage", nargs="+", type=float, required=True,
        help="各目录对应的覆盖率（如 0.1 0.3 0.7）",
    )
    parser.add_argument(
        "--samples", required=True,
        help="samples.parquet 路径（含 sample_id, haplogroup 列）",
    )
    parser.add_argument(
        "--output", required=True,
        help="逐样本输出 TSV 路径",
    )
    parser.add_argument(
        "--summary", default=None,
        help="汇总输出 TSV 路径（默认：output 同目录下 *_summary.tsv）",
    )
    parser.add_argument(
        "--threshold-full", type=float, default=0.8,
        help="top_candidate_weight 达到此阈值视为全分辨（默认 0.8）",
    )
    args = parser.parse_args(argv)

    if len(args.imputed_dirs) != len(args.coverage):
        parser.error("--imputed-dirs 和 --coverage 数量必须相同")

    samples_df = pd.read_parquet(args.samples, columns=["sample_id", "haplogroup"])
    logger.info(f"样本真实单倍群：{len(samples_df)} 条")

    df = compute_concordance(
        [Path(d) for d in args.imputed_dirs],
        args.coverage,
        samples_df,
        threshold_full=args.threshold_full,
    )

    if df.empty:
        logger.error("未找到有效评估数据，请检查目录结构")
        return 1

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, sep="\t", index=False)
    logger.info(f"逐样本 concordance 已写出：{out_path}（{len(df)} 行）")

    summary_df = summarize_concordance(df)
    summary_path = (
        Path(args.summary)
        if args.summary
        else out_path.with_name(out_path.stem + "_summary.tsv")
    )
    summary_df.to_csv(summary_path, sep="\t", index=False, float_format="%.2f")
    logger.info(f"汇总表已写出：{summary_path}")
    print(summary_df.to_string(index=False))

    return 0


if __name__ == "__main__":
    sys.exit(main())
