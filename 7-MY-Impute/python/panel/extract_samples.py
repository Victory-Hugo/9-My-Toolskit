"""
panel/extract_samples.py
从 Excel 质量控制 sheet 提取样本分型信息，与 VCF 真实样本取交集，
构建真实样本基因型矩阵并以 HDF5 格式存储（sample_genotypes.h5），
支持按行懒加载，避免将全量矩阵一次性读入内存。
"""

import sys
import argparse
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import pysam
import h5py

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

_BASE_TO_INT: dict[str, int] = {"A": 1, "C": 2, "G": 3, "T": 4}


def _encode_base(base: str) -> int:
    """碱基字符 → uint8 编码；非 ACGT 返回 0（N）"""
    if base is None:
        return 0
    return _BASE_TO_INT.get(base[0].upper(), 0)


def load_sample_haplogroups(
    xlsx_path: str | Path, sheet_name: str = "质量控制"
) -> pd.DataFrame:
    """
    读取样本分型表，返回 sample_id + haplogroup 表。
    列名映射：SampleID → sample_id，Haplogroup → haplogroup

    支持两种输入：
      - Excel（.xlsx/.xls）：读取 sheet_name 指定的工作表；
      - 纯文本（.tsv/.csv/.txt）：直接按制表符/逗号读取，忽略 sheet_name。
    推荐使用 TSV，避免携带数十 MB 的 Excel 文件。
    """
    xlsx_path = Path(xlsx_path)
    suffix = xlsx_path.suffix.lower()
    if suffix in (".tsv", ".csv", ".txt"):
        sep = "," if suffix == ".csv" else "\t"
        logger.info(f"读取分型表（文本）：{xlsx_path}")
        df = pd.read_csv(xlsx_path, sep=sep, usecols=["SampleID", "Haplogroup"])
    else:
        logger.info(f"读取分型表（Excel）：{xlsx_path}，sheet={sheet_name}")
        df = pd.read_excel(xlsx_path, sheet_name=sheet_name, usecols=["SampleID", "Haplogroup"])
    df = df.rename(columns={"SampleID": "sample_id", "Haplogroup": "haplogroup"})
    df = df.dropna(subset=["sample_id"])
    df["sample_id"] = df["sample_id"].astype(str).str.strip()
    df["haplogroup"] = df["haplogroup"].astype(str).str.strip()
    # 去掉私有突变后缀（PhyloMT 会在基础单倍群后追加 +XXXX 形式的私有突变）
    # 例如：R+16189 → R，M7b1a1+(16192) → M7b1a1，D4j+16311 → D4j
    df["haplogroup"] = df["haplogroup"].str.split("+").str[0].str.strip()
    logger.info(f"分型表样本数：{len(df)}")
    return df


def extract_sample_matrix(
    vcf_path: str | Path,
    sample_ids_in_scope: list[str],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    从 VCF 提取指定真实样本的基因型矩阵。

    返回
    ----
    matrix        : (n_samples, n_sites) uint8
    sample_ids    : (n_samples,) str
    site_positions: (n_sites,) int32，1-based rCRS 位置
    ref_bases     : (n_sites,) uint8，rCRS 参考碱基编码
    """
    vcf_path = Path(vcf_path)
    vcf = pysam.VariantFile(str(vcf_path))
    all_vcf_samples = list(vcf.header.samples)

    # 只取交集（排除 Haplogroup_* 祖先序列）
    vcf_real_samples = set(s for s in all_vcf_samples if not s.startswith("Haplogroup_"))
    scope_set = set(sample_ids_in_scope)
    intersect = [s for s in all_vcf_samples if s in scope_set and s in vcf_real_samples]

    logger.info(
        f"Excel 中目标样本：{len(scope_set)}，VCF 真实样本：{len(vcf_real_samples)}，"
        f"交集：{len(intersect)}"
    )
    sample_ids = np.array(intersect, dtype=object)
    n_samples = len(intersect)

    # 第一轮：收集变异位点
    site_positions = []
    ref_bases_enc = []
    for rec in vcf:
        site_positions.append(rec.pos)
        ref_bases_enc.append(_encode_base(rec.ref))

    n_sites = len(site_positions)
    site_positions = np.array(site_positions, dtype=np.int32)
    ref_bases = np.array(ref_bases_enc, dtype=np.uint8)

    matrix = np.zeros((n_samples, n_sites), dtype=np.uint8)

    # 第二轮：填充基因型
    logger.info("填充真实样本基因型矩阵（可能耗时较长）...")
    vcf.reset()

    for site_i, rec in enumerate(vcf):
        if site_i % 1000 == 0:
            logger.info(f"  位点 {site_i}/{n_sites}...")

        ref_enc = _encode_base(rec.ref)
        allele_encs = [ref_enc]
        if rec.alts:
            for alt in rec.alts:
                allele_encs.append(_encode_base(alt))

        for samp_i, sname in enumerate(intersect):
            samp = rec.samples[sname]
            gt = samp["GT"]
            if gt is None or gt == (None, None):
                matrix[samp_i, site_i] = 0   # 缺失 → N
            else:
                allele_idx = gt[0]
                if allele_idx is None:
                    matrix[samp_i, site_i] = 0
                elif allele_idx < len(allele_encs):
                    matrix[samp_i, site_i] = allele_encs[allele_idx]
                else:
                    matrix[samp_i, site_i] = 0

    vcf.close()
    return matrix, sample_ids, site_positions, ref_bases


def build_qc_report(
    xlsx_df: pd.DataFrame,
    vcf_real_samples: set[str],
    intersect_samples: list[str],
    nodes_df: pd.DataFrame | None,
    out_dir: Path,
) -> None:
    """生成 qc_samples.tsv 自检报告"""
    xlsx_ids = set(xlsx_df["sample_id"].tolist())
    intersect_set = set(intersect_samples)

    not_in_vcf = xlsx_ids - vcf_real_samples
    not_in_xlsx = vcf_real_samples - xlsx_ids
    haplogroup_mismatch = []

    if nodes_df is not None:
        valid_node_ids = set(nodes_df["node_id"].tolist())
        for _, row in xlsx_df.iterrows():
            hg = row["haplogroup"]
            if hg not in valid_node_ids:
                haplogroup_mismatch.append(row["sample_id"])

    lines = [
        f"Excel 样本数：{len(xlsx_ids)}",
        f"VCF 真实样本数：{len(vcf_real_samples)}",
        f"交集样本数：{len(intersect_set)}",
        f"Excel 中不在 VCF 的样本数：{len(not_in_vcf)}",
        f"VCF 中不在 Excel 的样本数：{len(not_in_xlsx)}",
        f"Excel 中 haplogroup 不在节点表的样本数：{len(haplogroup_mismatch)}",
    ]
    for line in lines:
        logger.info(line)

    qc_path = out_dir / "qc_samples.tsv"
    with open(qc_path, "w", encoding="utf-8") as fh:
        fh.write("category\tcount\texamples\n")
        fh.write(f"not_in_vcf\t{len(not_in_vcf)}\t{','.join(list(not_in_vcf)[:10])}\n")
        fh.write(f"not_in_xlsx\t{len(not_in_xlsx)}\t{','.join(list(not_in_xlsx)[:10])}\n")
        fh.write(
            f"haplogroup_not_in_nodes\t{len(haplogroup_mismatch)}\t"
            f"{','.join(haplogroup_mismatch[:10])}\n"
        )
    logger.info(f"QC 报告已保存：{qc_path}")


def extract_samples(
    vcf_path: str | Path,
    xlsx_path: str | Path,
    out_dir: str | Path,
    xlsx_sheet: str = "质量控制",
    nodes_parquet: str | Path | None = None,
) -> None:
    """
    完整流程：读 Excel → 与 VCF 取交集 → 构建矩阵 → 保存产物 + QC 报告
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    xlsx_df = load_sample_haplogroups(xlsx_path, xlsx_sheet)
    target_ids = xlsx_df["sample_id"].tolist()

    # 获取 VCF 真实样本集合（用于 QC 报告，不重开 VCF）
    vcf = pysam.VariantFile(str(vcf_path))
    all_vcf_samples = list(vcf.header.samples)
    vcf.close()
    vcf_real_set = set(s for s in all_vcf_samples if not s.startswith("Haplogroup_"))

    matrix, sample_ids, site_positions, ref_bases = extract_sample_matrix(
        vcf_path, target_ids
    )

    # 保存样本信息表
    # 从 xlsx_df 补充 haplogroup 信息
    id_to_hg = dict(zip(xlsx_df["sample_id"], xlsx_df["haplogroup"]))
    samples_df = pd.DataFrame({
        "sample_id": sample_ids.tolist(),
        "haplogroup": [id_to_hg.get(sid, "") for sid in sample_ids],
        "source": "xlsx_intersection",
    })
    samples_path = out_dir / "samples.parquet"
    samples_df.to_parquet(samples_path, index=False)
    logger.info(f"样本信息表已保存：{samples_path}（{len(samples_df)} 行）")

    # 保存基因型矩阵为 HDF5（支持懒加载，避免全量加载内存）
    # chunk 大小：每次预取 256 行，适合按后代样本批量读取
    geno_path = out_dir / "sample_genotypes.h5"
    with h5py.File(geno_path, "w") as hf:
        hf.create_dataset(
            "matrix", data=matrix,
            chunks=(256, matrix.shape[1]),
            compression="gzip", compression_opts=4,   # gzip-4：压缩率与随机访问速度的折衷
        )
        # h5py 用 bytes 存储字符串（兼容性最好）
        hf.create_dataset(
            "sample_ids",
            data=np.array([s.encode("utf-8") for s in sample_ids]),
        )
        hf.create_dataset("site_positions", data=site_positions)
        hf.create_dataset("ref_bases", data=ref_bases)
    logger.info(f"样本基因型矩阵已保存：{geno_path}，形状 {matrix.shape}")

    # QC 报告
    nodes_df = pd.read_parquet(nodes_parquet) if nodes_parquet else None
    build_qc_report(xlsx_df, vcf_real_set, sample_ids.tolist(), nodes_df, out_dir)


def main(argv=None):
    parser = argparse.ArgumentParser(description="提取真实样本矩阵 sample_genotypes.h5")
    parser.add_argument("--vcf", required=True, help="merged VCF 路径")
    parser.add_argument("--xlsx", required=True, help="Excel 文件路径")
    parser.add_argument("--sheet", default="质量控制", help="sheet 名称")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--nodes", default=None, help="nodes.parquet 路径（可选，用于 QC）")
    args = parser.parse_args(argv)

    extract_samples(args.vcf, args.xlsx, args.out, args.sheet, args.nodes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
