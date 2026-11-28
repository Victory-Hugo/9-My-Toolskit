"""
my_impute/calibrate.py
C3 后验校准器的端到端拟合驱动。

把原本散落在 pipe/4~6 的留出集流程收敛成一条命令 `my-impute calibrate`：

  1. 从面板自带的真实样本（sample_genotypes.h5 + samples.parquet）抽取留出集，
     无需外部真值 VCF；
  2. 在多个覆盖率下随机遮盖每个样本的观测位点，写出多样本 masked VCF（纯 numpy，
     不依赖 bcftools）；
  3. 复用生产填补路径 cli.impute.impute 逐覆盖率填补留出集；
  4. knn_compare.haplogroup_concordance 计算逐样本 concordance；
  5. knn_compare.calibrate_placement.fit_and_select 拟合 isotonic/platt，
     5-fold CV 选优，写出 placement_calibrator.json（默认落到面板目录，供 impute 自动加载）。

该流程计算量集中在第 3 步（逐样本填补），样本数 × 覆盖率数决定耗时，
故默认对留出集做上限截断（--max-samples），并允许 --jobs 并行。
"""

from __future__ import annotations

import logging
from pathlib import Path

import h5py
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# uint8 编码 → 碱基；与面板编码一致（A=1 C=2 G=3 T=4，0=N/缺失）。
_INT_TO_BASE = {1: "A", 2: "C", 3: "G", 4: "T"}
_MTDNA_CONTIG = "MT"  # 命中 cli.impute._MTDNA_CONTIG_ALIASES


def _select_holdout(
    sample_ids: np.ndarray,
    haplogroups: dict[str, str],
    max_samples: int,
    seed: int,
) -> list[int]:
    """
    选留出集行索引：仅保留有已知 haplogroup 的样本，随机截断到 max_samples。

    随机抽样（非分层）已足够拟合一个全局单调映射——校准器只关心
    top_candidate_weight 与命中率的关系，不依赖单倍群分布的精确还原。
    """
    eligible = [
        i for i, sid in enumerate(sample_ids)
        if haplogroups.get(sid, "") not in ("", "nan")
    ]
    rng = np.random.default_rng(seed)
    rng.shuffle(eligible)
    if max_samples > 0:
        eligible = eligible[:max_samples]
    return sorted(eligible)


def _write_masked_vcf(
    out_path: Path,
    sample_ids: list[str],
    site_positions: np.ndarray,
    ref_bases: np.ndarray,
    geno: np.ndarray,
    coverage: float,
    seed: int,
) -> int:
    """
    写出一份多样本 masked VCF。

    每个样本独立随机保留其 coverage 比例的非缺失位点，其余置 ./.（缺失）。
    返回写出的变异记录行数。

    geno: (n_samples, n_sites) uint8；行序与 sample_ids 对应。
    """
    rng = np.random.default_rng(seed)
    n_samples, n_sites = geno.shape

    # 逐样本生成保留掩码：在该样本的非缺失位点中随机保留 coverage 比例。
    keep = np.zeros_like(geno, dtype=bool)
    for r in range(n_samples):
        obs_idx = np.flatnonzero(geno[r] != 0)
        if obs_idx.size == 0:
            continue
        n_keep = max(1, int(round(obs_idx.size * coverage)))
        chosen = rng.choice(obs_idx, size=min(n_keep, obs_idx.size), replace=False)
        keep[r, chosen] = True

    lines: list[str] = [
        "##fileformat=VCFv4.2",
        f"##contig=<ID={_MTDNA_CONTIG}>",
        '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
    ]
    header_cols = ["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO", "FORMAT"]
    lines.append("\t".join(header_cols + sample_ids))

    body: list[str] = []
    for c in range(n_sites):
        ref_int = int(ref_bases[c])
        ref_base = _INT_TO_BASE.get(ref_int)
        if ref_base is None:
            continue  # ref 未知的位点跳过，无法写 REF

        col = geno[:, c]
        col_keep = keep[:, c]
        if not col_keep.any():
            continue  # 本位点所有样本都被遮盖/缺失，省略整行

        # 收集本位点出现的 ALT 碱基（保留且非 ref 的观测）。
        alt_bases: list[str] = []
        alt_index: dict[int, int] = {}  # 碱基 int → ALT 序号（1-based）
        for enc in np.unique(col[col_keep]):
            enc = int(enc)
            if enc == 0 or enc == ref_int:
                continue
            base = _INT_TO_BASE.get(enc)
            if base is None:
                continue
            alt_index[enc] = len(alt_bases) + 1
            alt_bases.append(base)

        gts: list[str] = []
        for r in range(n_samples):
            if not col_keep[r]:
                gts.append(".")
                continue
            enc = int(col[r])
            if enc == ref_int:
                gts.append("0")
            elif enc in alt_index:
                gts.append(str(alt_index[enc]))
            else:
                gts.append(".")

        alt_field = ",".join(alt_bases) if alt_bases else "."
        pos = int(site_positions[c])
        row = [
            _MTDNA_CONTIG, str(pos), ".", ref_base, alt_field,
            ".", "PASS", ".", "GT",
        ] + gts
        body.append("\t".join(row))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines + body) + "\n", encoding="utf-8")
    return len(body)


def _build_holdout_vcfs(
    panel_dir: Path,
    work_dir: Path,
    coverages: list[float],
    max_samples: int,
    seed: int,
) -> tuple[dict[float, Path], Path]:
    """
    从面板真实样本构造各覆盖率的 masked VCF。

    返回 (coverage → masked_vcf_path, samples_truth_parquet)。
    truth parquet 仅含留出集的 sample_id + haplogroup，供 concordance 比对。
    """
    samples_df = pd.read_parquet(
        panel_dir / "samples.parquet", columns=["sample_id", "haplogroup"]
    )
    haplo_lookup = dict(
        zip(samples_df["sample_id"].astype(str), samples_df["haplogroup"].astype(str))
    )

    with h5py.File(panel_dir / "sample_genotypes.h5", "r") as f:
        all_ids = np.array([s.decode() for s in f["sample_ids"][:]])
        site_positions = f["site_positions"][:]
        ref_bases = f["ref_bases"][:]
        rows = _select_holdout(all_ids, haplo_lookup, max_samples, seed)
        logger.info(
            f"留出集：{len(rows)} 样本（上限 {max_samples or '∞'}），"
            f"位点 {len(site_positions)}，覆盖率 {coverages}"
        )
        geno = f["matrix"][rows, :]

    holdout_ids = [str(all_ids[r]) for r in rows]

    truth_df = pd.DataFrame(
        {"sample_id": holdout_ids,
         "haplogroup": [haplo_lookup[s] for s in holdout_ids]}
    )
    truth_path = work_dir / "holdout_truth.parquet"
    truth_path.parent.mkdir(parents=True, exist_ok=True)
    truth_df.to_parquet(truth_path, index=False)

    vcf_paths: dict[float, Path] = {}
    for i, cov in enumerate(coverages):
        vcf_path = work_dir / f"masked_cov{cov}.vcf"
        n_rows = _write_masked_vcf(
            vcf_path, holdout_ids, site_positions, ref_bases, geno,
            cov, seed=seed + i + 1,
        )
        logger.info(f"  cov={cov}：写出 {n_rows} 个变异位点 → {vcf_path}")
        vcf_paths[cov] = vcf_path

    return vcf_paths, truth_path


def run_calibrate(
    panel_dir: Path,
    work_dir: Path,
    config_path: Path,
    rcrs_fasta: Path,
    calibrator_out: Path,
    coverages: list[float],
    max_samples: int,
    seed: int,
    ancestral_only: bool = True,
) -> Path:
    """
    端到端拟合并写出 placement_calibrator.json，返回其路径。

    config_path 须为 impute 可用的运行期配置（含 data.rcrs_fasta、runtime 段）。
    """
    from cli.impute import impute
    from knn_compare.haplogroup_concordance import compute_concordance
    from knn_compare.calibrate_placement import fit_and_select

    panel_dir = Path(panel_dir)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    # Step 1：构造留出集 masked VCF
    logger.info("=== Step 1: 构造留出集 masked VCF ===")
    vcf_paths, truth_path = _build_holdout_vcfs(
        panel_dir, work_dir, coverages, max_samples, seed
    )

    # Step 2：逐覆盖率填补
    logger.info("=== Step 2: 填补留出集 ===")
    imputed_dirs: list[Path] = []
    cov_order: list[float] = []
    for cov, vcf_path in vcf_paths.items():
        out_dir = work_dir / f"imputed_cov{cov}"
        logger.info(f"  cov={cov} → {out_dir}")
        impute(panel_dir, vcf_path, out_dir, config_path, ancestral_only=ancestral_only)
        imputed_dirs.append(out_dir)
        cov_order.append(cov)

    # Step 3：concordance
    logger.info("=== Step 3: 计算 concordance ===")
    truth_df = pd.read_parquet(truth_path)
    conc_df = compute_concordance(imputed_dirs, cov_order, truth_df)
    if conc_df.empty:
        raise RuntimeError("concordance 为空：填补结果目录未产出可评估样本")
    conc_path = work_dir / "concordance.tsv"
    conc_df.to_csv(conc_path, sep="\t", index=False)
    logger.info(f"  逐样本 concordance：{conc_path}（{len(conc_df)} 行）")

    # Step 4：拟合校准器
    logger.info("=== Step 4: 拟合后验校准器 ===")
    calibrator, _cv = fit_and_select(conc_df)

    calibrator_out = Path(calibrator_out)
    calibrator_out.parent.mkdir(parents=True, exist_ok=True)
    import json
    with open(calibrator_out, "w", encoding="utf-8") as fh:
        json.dump(calibrator, fh, ensure_ascii=False, indent=2)
    logger.info(
        f"校准器已写出：{calibrator_out}（method={calibrator['method']}，"
        f"拟合样本 {calibrator['fit_n_samples']}）"
    )
    return calibrator_out
