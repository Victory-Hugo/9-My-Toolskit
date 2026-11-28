# MY-Impute

Tree-aware mtDNA imputation CLI. Ships with a pre-built reference panel.
基于系统发育树的线粒体 DNA 填补命令行工具，自带参考面板。

## Install / 安装

```bash
conda env create -f environment.yaml
conda activate MY-Impute
pip install -e .
```

## Usage / 用法

```bash
# Check the bundled panel / 检查面板
my-impute check-panel

# Impute a VCF (rCRS coordinates) / 对 VCF 填补（rCRS 坐标）
my-impute impute --input sample.vcf.gz --out output/
```

Notes / 说明：
- VCF 输出默认过滤低置信 ALT（`--min-posterior-vcf 0.60`）；用 `--min-posterior-vcf 0` 关闭。
- 默认仅用祖先序列填补；`--no-ancestral-only` 改为同时使用样本基因型。

Each sample writes its own folder / 每个样本输出到独立目录：
`imputed.fasta`、`imputed.vcf`、`posterior.tsv`、`haplogroup_report.tsv`、
`placement_report.json`、`qc_report.json`（含义见 `docs/output-files.md`）。

## Commands / 命令

- `impute` — 对 VCF 中每个样本做填补 / impute every sample in a VCF
- `check-panel` — 校验面板文件完整性 / verify panel files
- `build-panel` — 从原始数据构建面板（见下）/ build the panel from raw inputs
- `example` / `config` — 生成示例目录 / 写出默认配置

## Building the Reference Panel / 构建参考面板

面板已预构建于 `panel/`，仅当更换源基因型、系统发育树或样本元数据时才需重建。
The panel is pre-built under `panel/`; rebuild only when inputs change.

**两份配置别混淆 / Two configs:**

| 文件 | 用途 |
| --- | --- |
| `configs/default.yaml` | 填补（`impute`）。只引用 `rcrs.fasta` 作坐标参照，**不含基因型**。 |
| `configs/build_panel.yaml` | 建库（`build-panel`）。面板基因型从这里的原始输入提取。 |

**基因型来源 / Genotype source：** `data.vcf` 中 `Haplogroup_*` 记录 → 祖先序列矩阵
（`ancestral.npz`）；真实样本 → 样本基因型矩阵（`sample_genotypes.h5`），并与分型表
取交集。均编码为 `A=1 C=2 G=3 T=4 N=0` 的 uint8 矩阵，列对应 1-based rCRS 位点。

**输入文件（已置于 `data/`）/ Inputs：**

| 配置项 | 文件 | 作用 |
| --- | --- | --- |
| `data.vcf` | `data/2-merged_clean.vcf.gz` (+ `.tbi`) | 含真实样本与 `Haplogroup_*` 祖先节点的合并 VCF |
| `data.phylotree_json` | `data/1-phylotree_build_17.3.json` | 树拓扑：节点表与分支突变 |
| `data.sample_table` | `data/3-sample_haplogroups.tsv` | 分型表（`SampleID`+`Haplogroup`），支持 .tsv/.csv/.txt/.xlsx |
| `data.unreliable_sites_tsv` | *(可选)* | 不可靠位点列表 |

> 旧 key `sample_xlsx` / `xlsx_sheet` 仍兼容。

**构建与校验 / Build & check：**

```bash
my-impute build-panel --config configs/build_panel.yaml --out ./panel
my-impute build-panel --check --panel panel/
```
