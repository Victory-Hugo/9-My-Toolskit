"""
panel/build_panel.py
Phase 1 顶层组装：按序调用所有底座构建步骤，写 manifest.json。
"""

import sys
import json
import hashlib
import argparse
import logging
import time
from pathlib import Path

import yaml
import numpy as np
import pandas as pd

from panel.build_node_table import build_node_table, save_node_table
from panel.parse_branch_mutations import parse_branch_mutations, save_branch_mutations
from panel.extract_ancestral import (
    extract_ancestral_matrix,
    save_ancestral_matrix,
    validate_against_nodes,
)
from panel.extract_samples import extract_samples
from panel.build_descendant_index import build_descendant_index, save_descendant_index
from panel.site_reliability import build_site_reliability, save_site_reliability

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def _md5(path: Path) -> str:
    """计算文件 MD5 checksum"""
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def save_node_sample_counts(
    nodes_df: pd.DataFrame, samples_df: pd.DataFrame, out_dir: Path
) -> Path:
    """
    统计每个节点的「直接分配」样本数，写出 node_sample_counts.json。
    供 impute 的 C1 频率先验使用（count_c ∝ P(样本 haplogroup == c) 的经验估计）。

    直接分配：每个样本仅在其 haplogroup 字段对应的最具体节点计一次，
    不做累积后代计数（累积会严重夸大高层祖先节点的先验）。
    """
    direct = samples_df["haplogroup"].value_counts().to_dict()
    counts = {
        str(nid): int(direct.get(str(nid), 0)) for nid in nodes_df["node_id"]
    }
    assigned = sum(1 for v in counts.values() if v > 0)
    logger.info(
        f"节点总数：{len(counts)}，有直接分配样本的节点：{assigned}，"
        f"总计数：{sum(counts.values())}"
    )
    out_path = out_dir / "node_sample_counts.json"
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(counts, fh)
    logger.info(f"节点样本数统计已保存：{out_path}")
    return out_path


def load_config(config_path: str | Path) -> dict:
    """加载 YAML 配置文件"""
    with open(config_path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    return cfg


def _project_root(config_path: Path, cfg: dict) -> Path:
    """优先使用阶段配置中声明的项目根目录。"""
    base_dir = cfg.get("project", {}).get("base_dir")
    if base_dir:
        return Path(base_dir)
    return config_path.parent.parent


def _resolve_path(project_root: Path, path_value: str | Path) -> Path:
    """解析相对项目根目录的路径。"""
    path = Path(path_value)
    if path.is_absolute():
        return path
    return project_root / path


def build_panel(config_path: str | Path, out_dir: str | Path) -> None:
    """
    完整 Phase 1 流程：
    1. 节点表
    2. 分支突变表
    3. 祖先序列矩阵
    4. 真实样本矩阵
    5. 后代样本索引
    6. 位点可靠性表
    7. manifest.json
    """
    config_path = Path(config_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cfg = load_config(config_path)
    project_root = _project_root(config_path, cfg)

    data_cfg = cfg["data"]
    vcf_path      = _resolve_path(project_root, data_cfg["vcf"])
    json_path     = _resolve_path(project_root, data_cfg["phylotree_json"])
    # 样本分型表（TSV/CSV/Excel）。新 key 为 sample_table；兼容旧 key sample_xlsx。
    sample_table_value = data_cfg.get("sample_table", data_cfg.get("sample_xlsx"))
    if sample_table_value is None:
        raise KeyError("配置 data 段缺少 sample_table（样本分型表路径）")
    xlsx_path     = _resolve_path(project_root, sample_table_value)
    # sheet 名仅在分型表为 Excel 时生效；新 key 为 sheet_name，兼容旧 key xlsx_sheet。
    xlsx_sheet    = data_cfg.get("sheet_name", data_cfg.get("xlsx_sheet", "质量控制"))
    unreliable_value = data_cfg.get("unreliable_sites_tsv")
    unreliable_tsv = (
        _resolve_path(project_root, unreliable_value) if unreliable_value else None
    )

    start_time = time.time()
    checksums = {}

    # --- Step 1: 节点表 ---
    logger.info("=== Step 1: 构建节点表 ===")
    nodes_df = build_node_table(json_path)
    nodes_path = save_node_table(nodes_df, out_dir)
    checksums["nodes.parquet"] = _md5(nodes_path)

    # --- Step 2: 分支突变表 ---
    logger.info("=== Step 2: 解析分支突变表 ===")
    mut_df = parse_branch_mutations(json_path)
    mut_path = save_branch_mutations(mut_df, out_dir)
    checksums["branch_mutations.parquet"] = _md5(mut_path)

    # --- Step 3: 祖先序列矩阵 ---
    logger.info("=== Step 3: 提取祖先序列矩阵 ===")
    matrix_anc, node_ids, site_positions, ref_bases = extract_ancestral_matrix(vcf_path)
    # 提前拦截空矩阵：VCF 里没有以 "Haplogroup_" 开头的祖先序列样本列时，
    # 祖先矩阵会是 0 行，导致整个面板不可用（自检才报「节点数不一致：矩阵 0」）。
    # 在此直接中止并给出可操作的诊断，而不是写出一个空面板。
    if len(node_ids) == 0:
        raise ValueError(
            f"祖先序列矩阵为空：VCF {vcf_path} 中没有以 'Haplogroup_' 开头的样本列。\n"
            "面板的祖先基因型来自这些列。请确认合并 VCF 已包含 PhyloTree 祖先节点序列"
            "（样本名形如 Haplogroup_L3、Haplogroup_R0 …），或核对样本命名前缀。"
        )
    anc_path = save_ancestral_matrix(matrix_anc, node_ids, site_positions, ref_bases, out_dir)
    checksums["ancestral.npz"] = _md5(anc_path)
    validate_against_nodes(node_ids, nodes_path)

    # --- Step 4: 真实样本矩阵 ---
    logger.info("=== Step 4: 提取真实样本矩阵 ===")
    extract_samples(
        vcf_path, xlsx_path, out_dir, xlsx_sheet, nodes_parquet=nodes_path
    )
    geno_path = out_dir / "sample_genotypes.h5"
    checksums["sample_genotypes.h5"] = _md5(geno_path)
    checksums["samples.parquet"] = _md5(out_dir / "samples.parquet")

    # --- Step 5: 后代样本索引 ---
    logger.info("=== Step 5: 构建后代样本索引 ===")
    samples_df = pd.read_parquet(out_dir / "samples.parquet")
    desc_df, rev_df = build_descendant_index(nodes_df, samples_df)
    save_descendant_index(desc_df, rev_df, out_dir)
    checksums["descendant_index.parquet"] = _md5(out_dir / "descendant_index.parquet")

    # --- Step 5b: 节点直接分配样本数（C1 频率先验）---
    # 每个样本只在其最具体节点（haplogroup 字段）计一次，不累加到祖先节点，
    # 避免低覆盖时定位偏向 L3/mt-MRCA 等大分支。impute 开启 use_freq_prior 时读取。
    logger.info("=== Step 5b: 统计节点直接分配样本数 ===")
    counts_path = save_node_sample_counts(nodes_df, samples_df, out_dir)
    checksums["node_sample_counts.json"] = _md5(counts_path)

    # --- Step 6: 位点可靠性表 ---
    logger.info("=== Step 6: 生成位点可靠性表 ===")
    site_pos_list = site_positions.tolist()
    reliability_df = build_site_reliability(
        site_pos_list, unreliable_tsv=unreliable_tsv
    )
    reliability_path = save_site_reliability(reliability_df, out_dir)
    checksums["site_reliability.tsv"] = _md5(reliability_path)

    # --- Step 7: manifest ---
    elapsed = time.time() - start_time
    manifest = {
        "build_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_seconds": round(elapsed, 1),
        "config": str(config_path),
        "n_nodes": int(len(nodes_df)),
        "n_samples": int(len(samples_df)),
        "n_variant_sites": int(len(site_positions)),
        "checksums": checksums,
    }
    manifest_path = out_dir / "manifest.json"
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    logger.info(f"manifest.json 已写入：{manifest_path}")
    logger.info(f"Phase 1 完成，耗时 {elapsed:.1f}s")


def check_panel(panel_dir: str | Path) -> None:
    """
    自检：验证面板产物完整性。
    """
    panel_dir = Path(panel_dir)
    logger.info(f"=== 面板自检：{panel_dir} ===")

    required = [
        "nodes.parquet", "branch_mutations.parquet",
        "ancestral.npz", "sample_genotypes.h5",
        "samples.parquet", "descendant_index.parquet",
        "node_sample_counts.json",
        "site_reliability.tsv", "manifest.json",
    ]
    for fname in required:
        fpath = panel_dir / fname
        if not fpath.exists():
            logger.error(f"缺少文件：{fpath}")
        else:
            logger.info(f"OK  {fname}")

    # 可选增强产物：缺失不影响 impute（自动退化），仅作提示。
    optional = ["placement_calibrator.json"]
    for fname in optional:
        if (panel_dir / fname).exists():
            logger.info(f"OK  {fname}（可选）")
        else:
            logger.info(
                f"--  {fname}（可选，缺失）：未做 C3 后验校准，impute 将使用原始打分；"
                "如需校准请运行留出集评估 knn_compare.calibrate_placement"
            )

    # 验证节点数与祖先矩阵一致
    nodes_df = pd.read_parquet(panel_dir / "nodes.parquet")
    anc = np.load(panel_dir / "ancestral.npz", allow_pickle=True)
    n_nodes_table = len(nodes_df)
    n_nodes_matrix = len(anc["node_ids"])
    if n_nodes_table != n_nodes_matrix:
        logger.error(f"节点数不一致：表 {n_nodes_table}，矩阵 {n_nodes_matrix}")
    else:
        logger.info(f"节点数一致：{n_nodes_table}")

    # 验证 manifest checksum
    with open(panel_dir / "manifest.json") as fh:
        manifest = json.load(fh)
    logger.info(
        f"面板构建时间：{manifest['build_time']}，"
        f"节点 {manifest['n_nodes']}，样本 {manifest['n_samples']}，"
        f"变异位点 {manifest['n_variant_sites']}"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="构建 tree-aware mtDNA 填补面板（Phase 1）")
    parser.add_argument("--config", default="configs/build_panel.yaml", help="配置文件路径")
    parser.add_argument("--out", default="panel", help="输出目录")
    parser.add_argument("--check", action="store_true", help="自检已有面板")
    parser.add_argument("--panel", default=None, help="自检时指定面板目录")
    args = parser.parse_args(argv)

    if args.check:
        panel_dir = args.panel or args.out
        check_panel(panel_dir)
    else:
        build_panel(args.config, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
