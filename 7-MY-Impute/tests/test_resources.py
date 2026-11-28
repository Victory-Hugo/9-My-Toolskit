import sys
from pathlib import Path


APP_ROOT = Path(__file__).resolve().parents[1]
PYTHON_DIR = APP_ROOT / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))


def test_builtin_resource_paths_exist():
    from my_impute.resources import (
        DEFAULT_CONFIG_PATH,
        EXAMPLE_VCF_PATH,
        PANEL_DIR,
        RCRS_FASTA_PATH,
    )

    assert PANEL_DIR.exists()
    assert (PANEL_DIR / "manifest.json").exists()
    assert RCRS_FASTA_PATH.exists()
    assert DEFAULT_CONFIG_PATH.exists()
    assert EXAMPLE_VCF_PATH.exists()


def test_panel_check_reports_required_files():
    from my_impute.resources import check_panel

    report = check_panel()

    assert report.ok is True
    assert not report.missing
    assert "sample_genotypes.h5" in report.present
