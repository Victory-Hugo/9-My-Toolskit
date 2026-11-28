"""
cli/impute.py
MVP 填补器命令行入口。
"""

import sys
import json
import logging
import argparse
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator
import contextvars

import numpy as np
import pandas as pd
import pysam
import yaml
import h5py

from impute.filter_candidates import build_lineage_map, filter_candidates_by_topology
from impute.collect_haplotypes import collect_haplotypes_anc_only
from impute.resolve_placement import (
    resolve_placement,
    write_placement_report,
    load_calibrator,
)

_PROGRESS_CURRENT: contextvars.ContextVar[int] = contextvars.ContextVar(
    "my_impute_progress_current", default=0
)
_PROGRESS_TOTAL: contextvars.ContextVar[int] = contextvars.ContextVar(
    "my_impute_progress_total", default=1
)


def set_runtime_progress(current: int, total: int) -> None:
    _PROGRESS_CURRENT.set(max(0, int(current)))
    _PROGRESS_TOTAL.set(max(1, int(total)))


def _progress_bar(width: int = 20) -> str:
    current = _PROGRESS_CURRENT.get()
    total = _PROGRESS_TOTAL.get()
    ratio = min(1.0, max(0.0, current / total))
    done = int(round(ratio * width))
    return f"[{'#' * done}{'-' * (width - done)}] {int(round(ratio * 100)):3d}%"


class RuntimeLogFormatter(logging.Formatter):
    _LEVEL_NAMES = {"WARNING": "WARN", "CRITICAL": "ERROR"}

    def __init__(self, *args, use_color: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        label = self._LEVEL_NAMES.get(record.levelname, record.levelname)
        timestamp = self.formatTime(record, self.datefmt)
        bar = _progress_bar()
        if self.use_color:
            bar = f"\033[36m{bar}\033[0m"
        return f"[{label}] {timestamp} {bar} {record.getMessage()}"


def configure_runtime_logging(stream=None, level: int = logging.INFO) -> None:
    stream = stream or sys.stderr
    use_color = bool(getattr(stream, "isatty", lambda: False)())
    formatter = RuntimeLogFormatter(
        datefmt="%Y-%m-%d %H:%M:%S",
        use_color=use_color,
    )
    root = logging.getLogger()
    managed = False
    for handler in root.handlers:
        if getattr(handler, "_my_impute_runtime_handler", False):
            handler.setFormatter(formatter)
            handler.setLevel(level)
            handler.stream = stream
            managed = True
        elif (
            handler.formatter is not None
            and getattr(handler.formatter, "_fmt", None) == "%(levelname)s %(message)s"
        ):
            handler.setFormatter(formatter)
            handler.setLevel(level)
            handler._my_impute_runtime_handler = True
            if isinstance(handler, logging.StreamHandler):
                handler.stream = stream
            managed = True
            break
    if not managed:
        handler = logging.StreamHandler(stream)
        handler.setFormatter(formatter)
        handler.setLevel(level)
        handler._my_impute_runtime_handler = True
        root.addHandler(handler)
    root.setLevel(level)


configure_runtime_logging()
logger = logging.getLogger(__name__)

_BASE_TO_INT = {"A": 1, "C": 2, "G": 3, "T": 4}
_MTDNA_CONTIG_ALIASES = {"chrm", "mt", "chr26", "26"}


def _encode_base(base: str) -> int:
    if base is None:
        return 0
    return _BASE_TO_INT.get(base[0].upper(), 0)


def _is_mtdna_contig(contig: str | None) -> bool:
    """Return True for supported mtDNA chromosome aliases in input VCFs."""
    return contig is not None and contig.strip().lower() in _MTDNA_CONTIG_ALIASES


@contextmanager
def open_variant_file_quietly(vcf_path: str | Path) -> Iterator[pysam.VariantFile]:
    """Open a VCF while suppressing htslib's non-actionable parse/index chatter."""
    previous_verbosity = pysam.set_verbosity(0)
    vcf = None
    try:
        vcf = pysam.VariantFile(str(vcf_path))
        yield vcf
    finally:
        if vcf is not None:
            vcf.close()
        pysam.set_verbosity(previous_verbosity)


def load_panel(
    panel_dir: Path,
    ancestral_only: bool = False,
    use_freq_prior: bool = False,
    use_site_weights: bool = False,
) -> dict:
    """
    加载面板产物。

    ancestral_only=False（默认/原始版）：
      祖先矩阵全量加载；样本矩阵 HDF5 懒加载，后代索引全量加载。
    ancestral_only=True（B4 祖先序列边缘化版）：
      仅加载祖先矩阵与节点元数据，跳过 HDF5 与后代索引（更快、无 I/O）。
    """
    panel_dir = Path(panel_dir)
    mode = "ancestral-only" if ancestral_only else "sample+ancestral"
    logger.info(f"Loading panel: {panel_dir} ({mode})")

    anc_data = np.load(panel_dir / "ancestral.npz", allow_pickle=True)
    reliability_df = pd.read_csv(panel_dir / "site_reliability.tsv", sep="\t")
    nodes_df = pd.read_parquet(panel_dir / "nodes.parquet")
    site_positions = anc_data["site_positions"]

    rel_dict: dict[int, bool] = dict(
        zip(reliability_df["pos"].astype(int), reliability_df["reliable"].astype(bool))
    )
    site_mask = np.array(
        [rel_dict.get(int(p), True) for p in site_positions], dtype=bool
    )
    unreliable_positions = set(int(p) for p in site_positions[~site_mask])

    panel: dict = {
        "anc_matrix": anc_data["matrix"],
        "node_ids": anc_data["node_ids"],
        "site_positions": site_positions,
        "ref_bases": anc_data["ref_bases"],
        "site_mask": site_mask,
        "unreliable_positions": unreliable_positions,
        "nodes_df": nodes_df,
        "lineage_map": build_lineage_map(nodes_df),
        "ancestral_only": ancestral_only,
    }

    # C1：归一化对数频率先验（∝ 每节点后代样本数）
    if use_freq_prior:
        counts_path = panel_dir / "node_sample_counts.json"
        with open(counts_path) as f:
            counts_dict = json.load(f)
        node_ids_list = [str(nid) for nid in anc_data["node_ids"]]
        counts = np.array(
            [max(counts_dict.get(nid, 0), 1) for nid in node_ids_list],
            dtype=np.float64,
        )
        panel["log_priors"] = np.log(counts) - np.log(counts.sum())
        logger.info(f"Frequency prior loaded: nodes={len(counts)}, nonzero={int((counts > 1).sum())}")

    # C2：同塑感知位点权重（∝ 1/复发度），与 site_positions 对齐
    if use_site_weights:
        bm_df = pd.read_parquet(panel_dir / "branch_mutations.parquet")
        recurrence: dict[int, int] = (
            bm_df.groupby("pos")["node_id"].nunique().to_dict()
        )
        sw = np.array(
            [1.0 / recurrence.get(int(p), 1) for p in site_positions],
            dtype=np.float64,
        )
        sw /= sw.mean()  # 归一化：平均权重=1，量纲与等权可比
        panel["site_weights"] = sw
        logger.info(
            f"Site weights loaded: recurrent_sites={len(recurrence)}, "
            f"range=[{sw.min():.3f}, {sw.max():.3f}]"
        )

    # C3：后验校准器（把 top_candidate_weight 矫正为可信概率）。
    # 文件缺失时 load_calibrator 返回 identity，不改动权重，向后兼容。
    panel["calibrator"] = load_calibrator(panel_dir / "placement_calibrator.json")
    _cal_method = panel["calibrator"].get("method", "identity")
    if _cal_method != "identity":
        logger.info(f"Posterior calibrator loaded: method={_cal_method}")

    if not ancestral_only:
        h5_path = panel_dir / "sample_genotypes.h5"
        sample_h5 = h5py.File(h5_path, "r")
        sample_ids = sample_h5["sample_ids"][:].astype(str)
        desc_df = pd.read_parquet(panel_dir / "descendant_index.parquet")
        descendant_index = {
            row["node_id"]: list(row["sample_ids"]) if row["sample_ids"] is not None else []
            for _, row in desc_df.iterrows()
        }
        panel["sample_h5"] = sample_h5
        panel["sample_ids"] = sample_ids
        panel["descendant_index"] = descendant_index
        logger.info(
            f"Panel ready: nodes={len(anc_data['node_ids'])}, "
            f"samples={len(sample_ids)}, sites={len(site_positions)}"
        )
    else:
        logger.info(
            f"Panel ready: nodes={len(anc_data['node_ids'])}, "
            f"sites={len(site_positions)}, hdf5=off"
        )

    return panel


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


def _impute_runtime_config(cfg: dict) -> dict:
    """兼容旧 default.yaml 和阶段配置的参数布局。"""
    if "runtime" not in cfg:
        return cfg

    runtime = cfg.get("runtime", {})
    return {
        "scoring": {
            "error_rate":            runtime.get("error_rate", 0.005),
            "use_freq_prior":        bool(runtime.get("use_freq_prior", False)),
            "use_site_weights":      bool(runtime.get("use_site_weights", False)),
            "resolve_full_threshold": float(runtime.get("resolve_full_threshold", 0.8)),
        },
        "candidate_selection": {
            "delta": runtime.get("candidate_delta", 4.605),
            "n_max": runtime.get("candidate_n_max", 10),
            "topo_max_dist": runtime.get("candidate_topo_max_dist", 0),
        },
        "quality_thresholds": {
            "A": runtime.get("quality_A", 0.9),
            "B": runtime.get("quality_B", 0.7),
            "C": runtime.get("quality_C", 0.4),
        },
        "imputation": {
            "min_posterior_fasta": runtime.get("min_posterior_fasta", 0.0),
            "min_posterior_vcf": runtime.get("min_posterior_vcf", 0.0),
        },
    }


def parse_vcf_sample(
    vcf_path: Path,
    sample_name: str,
    site_positions: np.ndarray,
) -> dict[int, int]:
    """
    从 VCF 解析指定样本的观测等位字典 {pos → uint8}。
    仅保留在 site_positions 中出现的位点（或所有位点）。
    """
    pos_set = set(int(p) for p in site_positions)
    observed = {}

    with open_variant_file_quietly(vcf_path) as vcf:
        for rec in vcf:
            if not _is_mtdna_contig(rec.contig):
                continue
            if rec.pos not in pos_set:
                continue
            samp = rec.samples[sample_name]
            gt = samp["GT"]
            if gt is None or gt == (None, None):
                continue
            allele_idx = gt[0]
            if allele_idx is None:
                continue
            if allele_idx == 0:
                allele_enc = _encode_base(rec.ref)
            elif rec.alts and allele_idx <= len(rec.alts):
                allele_enc = _encode_base(rec.alts[allele_idx - 1])
            else:
                allele_enc = 0
            if allele_enc != 0:
                observed[rec.pos] = allele_enc
    return observed


def impute_one_sample(
    sample_id: str,
    observed: dict[int, int],
    panel: dict,
    cfg: dict,
    out_dir: Path,
    rcrs_fasta: str | Path,
) -> None:
    """
    对单个样本执行完整填补流程并写出所有输出。
    """
    from impute.score_nodes import score_nodes
    from impute.select_candidates import select_candidates
    from impute.collect_haplotypes import collect_haplotypes
    from impute.impute_sites import impute_all_sites
    from impute.write_outputs import (
        write_fasta, write_vcf, write_posterior_table,
        write_haplogroup_report, write_qc_report,
    )

    out_dir.mkdir(parents=True, exist_ok=True)

    scoring_cfg   = cfg.get("scoring", {})
    cand_cfg      = cfg.get("candidate_selection", {})
    quality_cfg   = cfg.get("quality_thresholds", {})
    impute_cfg    = cfg.get("imputation", {})

    error_rate    = float(scoring_cfg.get("error_rate", 0.005))
    delta         = float(cand_cfg.get("delta", 4.605))
    n_max         = int(cand_cfg.get("n_max", 10))
    topo_max_dist = int(cand_cfg.get("topo_max_dist", 0))   # B2：<=0 关闭拓扑过滤
    min_posterior_vcf = float(impute_cfg.get("min_posterior_vcf", 0.0))

    # Step 1: 打分（C1 频率先验 + C2 同塑加权可选）
    scores = score_nodes(
        observed,
        panel["anc_matrix"],
        panel["site_positions"],
        panel["site_mask"],
        error_rate=error_rate,
        log_priors=panel.get("log_priors"),
        site_weights=panel.get("site_weights"),
    )

    # Step 2: 候选节点
    cand_indices, cand_weights = select_candidates(scores, delta=delta, n_max=n_max)

    # Step 2b（B2）：树拓扑 / 谱系距离过滤，剔除无关支系离群候选
    n_before = len(cand_indices)
    if topo_max_dist > 0:
        cand_indices, cand_weights = filter_candidates_by_topology(
            cand_indices, cand_weights, scores,
            panel["node_ids"], panel["lineage_map"], topo_max_dist,
        )
    logger.info(
        f"{sample_id}: candidates={len(cand_indices)}, "
        f"before_topology={n_before}, top_score={scores.max():.2f}"
    )

    # Step 3: 候选单倍型池
    if panel.get("ancestral_only", False):
        # B4 Route B：仅用祖先序列边缘化，无 HDF5 I/O
        H, w = collect_haplotypes_anc_only(
            cand_indices, cand_weights, panel["anc_matrix"]
        )
    else:
        # 原始版：样本基因型 + 祖先序列
        H, w = collect_haplotypes(
            cand_indices, cand_weights,
            panel["node_ids"], panel["anc_matrix"],
            panel["sample_ids"], panel["sample_h5"]["matrix"],
            panel["descendant_index"],
        )

    # Step 4: 填补
    best_alleles, posteriors, sources = impute_all_sites(
        observed,
        panel["unreliable_positions"],
        H, w,
        panel["site_positions"],
    )

    # Step 5: C3 置位报告
    placement = resolve_placement(
        cand_indices, cand_weights, panel["node_ids"],
        threshold_full=float(cfg.get("scoring", {}).get("resolve_full_threshold", 0.8)),
        calibrator=panel.get("calibrator"),
    )
    write_placement_report(placement, out_dir)

    # Step 6: 写出序列与其他报告
    write_fasta(sample_id, best_alleles, panel["site_positions"], rcrs_fasta, out_dir)
    write_vcf(
        sample_id, best_alleles, posteriors, sources,
        panel["site_positions"], panel["ref_bases"], out_dir,
        min_posterior_vcf=min_posterior_vcf,
    )
    write_posterior_table(best_alleles, posteriors, sources, panel["site_positions"], out_dir)
    write_haplogroup_report(
        cand_indices, cand_weights, scores,
        panel["node_ids"],
        panel.get("descendant_index", {}),   # ancestral_only 时无后代索引，传空字典
        out_dir,
    )
    write_qc_report(
        sample_id, sources, cand_indices, cand_weights, scores,
        panel["node_ids"], posteriors, quality_cfg, out_dir
    )


def impute(
    panel_dir: str | Path,
    input_vcf: str | Path,
    out_root: str | Path,
    config_path: str | Path,
    ancestral_only: bool = False,
    progress_callback: Callable[[str, int, int], None] | None = None,
) -> None:
    """
    批量填补：对输入 VCF 中的每个样本执行填补。
    每个样本输出到独立子目录 out_root/<sample_id>/。
    ancestral_only=True 时启用 B4 祖先序列边缘化模式。
    """
    panel_dir  = Path(panel_dir)
    input_vcf  = Path(input_vcf)
    out_root   = Path(out_root)
    config_path = Path(config_path)

    with open(config_path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)

    # ancestral_only 可从配置或命令行两处开启
    anc_only = ancestral_only or bool(cfg.get("runtime", {}).get("ancestral_only", False))

    project_root = _project_root(config_path, cfg)
    rcrs_fasta = _resolve_path(project_root, cfg["data"]["rcrs_fasta"])
    runtime_cfg = _impute_runtime_config(cfg)

    use_freq_prior   = bool(runtime_cfg["scoring"].get("use_freq_prior", False))
    use_site_weights = bool(runtime_cfg["scoring"].get("use_site_weights", False))

    panel = load_panel(
        panel_dir,
        ancestral_only=anc_only,
        use_freq_prior=use_freq_prior,
        use_site_weights=use_site_weights,
    )

    with open_variant_file_quietly(input_vcf) as vcf:
        input_samples = list(vcf.header.samples)
    set_runtime_progress(0, len(input_samples))
    logger.info(f"Input samples: {len(input_samples)}, mode={'ancestral-only' if anc_only else 'sample+ancestral'}")

    try:
        total = len(input_samples)
        for index, sample_id in enumerate(input_samples, start=1):
            logger.info(f"Processing sample: {sample_id}")
            out_dir = out_root / sample_id

            observed = parse_vcf_sample(input_vcf, sample_id, panel["site_positions"])
            logger.info(f"{sample_id}: observed_sites={len(observed)}")

            impute_one_sample(
                sample_id, observed, panel, runtime_cfg, out_dir, rcrs_fasta
            )
            set_runtime_progress(index, total)
            logger.info(f"Sample done: {sample_id}")
            if progress_callback is not None:
                progress_callback(sample_id, index, total)
    finally:
        if not anc_only:
            panel["sample_h5"].close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="tree-aware mtDNA 填补")
    parser.add_argument("--panel", required=True, help="面板目录")
    parser.add_argument("--input", required=True, help="输入 VCF 路径（rCRS 坐标）")
    parser.add_argument("--out", required=True, help="输出根目录")
    parser.add_argument(
        "--config", default="configs/default.yaml", help="配置文件路径"
    )
    parser.add_argument(
        "--ancestral-only", action="store_true",
        help="仅使用祖先序列边缘化填补，跳过 HDF5 样本基因型"
    )
    args = parser.parse_args(argv)

    impute(args.panel, args.input, args.out, args.config,
           ancestral_only=args.ancestral_only)
    return 0


if __name__ == "__main__":
    sys.exit(main())
