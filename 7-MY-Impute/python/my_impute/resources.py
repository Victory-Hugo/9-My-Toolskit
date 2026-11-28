from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


APP_ROOT = Path(__file__).resolve().parents[2]
PANEL_DIR = APP_ROOT / "panel"
DATA_DIR = APP_ROOT / "data"
RCRS_FASTA_PATH = DATA_DIR / "reference" / "rcrs.fasta"
CONFIG_DIR = APP_ROOT / "configs"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "default.yaml"
BUILD_CONFIG_PATH = CONFIG_DIR / "build_panel.yaml"
EXAMPLE_DIR = APP_ROOT / "examples"
EXAMPLE_VCF_PATH = EXAMPLE_DIR / "Random_masked.vcf"

REQUIRED_PANEL_FILES = (
    "ancestral.npz",
    "branch_mutations.parquet",
    "descendant_index.parquet",
    "manifest.json",
    "node_sample_counts.json",
    "nodes.parquet",
    "sample_genotypes.h5",
    "site_reliability.tsv",
)

# 可选增强产物：缺失不影响 impute 正常运行。
#   placement_calibrator.json —— C3 后验校准器，由留出集评估
#   （knn_compare.calibrate_placement）拟合生成；缺失时 load_calibrator
#   自动退化为 identity（不校准），不报错。
OPTIONAL_PANEL_FILES = (
    "placement_calibrator.json",
)


@dataclass(frozen=True)
class PanelReport:
    panel_dir: Path
    present: tuple[str, ...]
    missing: tuple[str, ...]
    optional_present: tuple[str, ...] = ()
    optional_missing: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.missing


def app_root() -> Path:
    return APP_ROOT


def resolve_path(path: str | Path | None, default: Path) -> Path:
    if path is None:
        return default
    return Path(path).expanduser().resolve()


def check_panel(panel_dir: str | Path | None = None) -> PanelReport:
    root = resolve_path(panel_dir, PANEL_DIR)
    present: list[str] = []
    missing: list[str] = []
    for name in REQUIRED_PANEL_FILES:
        if (root / name).exists():
            present.append(name)
        else:
            missing.append(name)
    opt_present: list[str] = []
    opt_missing: list[str] = []
    for name in OPTIONAL_PANEL_FILES:
        if (root / name).exists():
            opt_present.append(name)
        else:
            opt_missing.append(name)
    return PanelReport(
        root,
        tuple(present),
        tuple(missing),
        tuple(opt_present),
        tuple(opt_missing),
    )
