import sys
from pathlib import Path
import re


APP_ROOT = Path(__file__).resolve().parents[1]
PYTHON_DIR = APP_ROOT / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))


def test_cli_help_lists_user_commands(capsys):
    from my_impute.cli import main

    exit_code = main(["--help"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "MY-Impute" in captured.out
    assert "impute" in captured.out
    assert "check-panel" in captured.out
    assert "config" in captured.out


def test_config_command_writes_default_yaml(tmp_path):
    import yaml

    from my_impute.cli import main

    out_path = tmp_path / "default.yaml"
    exit_code = main(["config", "--write", str(out_path)])

    assert exit_code == 0
    data = yaml.safe_load(out_path.read_text(encoding="utf-8"))
    assert data["runtime"]["min_posterior_vcf"] == 0.60
    assert data["runtime"]["ancestral_only"] is True
    assert data["data"]["rcrs_fasta"] == "data/reference/rcrs.fasta"


def test_check_panel_succeeds_with_builtin_panel(capsys):
    from my_impute.cli import main

    exit_code = main(["check-panel"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "panel" in captured.out.lower()
    assert "ancestral.npz" in captured.out


def test_runtime_logger_uses_timestamped_bracket_format(capsys):
    import logging

    from cli.impute import RuntimeLogFormatter

    formatter = RuntimeLogFormatter(datefmt="%Y-%m-%d %H:%M:%S")
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Run started",
        args=(),
        exc_info=None,
    )

    assert re.match(
        r"^\[INFO\] \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} "
        r"\[[#-]{20}\]\s+\d{1,3}% Run started$",
        formatter.format(record),
    )


def test_impute_runtime_output_uses_only_timestamp_progress_lines(
    tmp_path, capsys, monkeypatch
):
    from my_impute import cli as my_cli

    def fake_run(*args, **kwargs):
        import logging

        logging.getLogger(__name__).info("Fake impute run")

    monkeypatch.setattr(my_cli, "_run_single_impute", fake_run)

    exit_code = my_cli.main(
        [
            "impute",
            "--input",
            str(my_cli.EXAMPLE_VCF_PATH),
            "--out",
            str(tmp_path),
        ]
    )

    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert exit_code == 0
    assert lines
    assert all(
        re.match(
            r"^\[INFO\] \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} "
            r"\[[#-]{20}\]\s+\d{1,3}% .+",
            line,
        )
        for line in lines
    )


def test_input_list_resolves_relative_paths_and_ignores_comments(tmp_path):
    from my_impute.cli import _read_input_list

    input_dir = tmp_path / "inputs"
    input_dir.mkdir()
    first = input_dir / "a.vcf"
    second = input_dir / "b.vcf.gz"
    first.write_text("placeholder", encoding="utf-8")
    second.write_text("placeholder", encoding="utf-8")
    list_path = input_dir / "input_list.txt"
    list_path.write_text(
        "\n# comment\n"
        "a.vcf\n"
        f"{second}\n",
        encoding="utf-8",
    )

    assert _read_input_list(list_path) == [first.resolve(), second.resolve()]


def test_list_mode_output_root_uses_vcf_stem(tmp_path):
    from my_impute.cli import _list_item_out_dir

    assert _list_item_out_dir(tmp_path, Path("sample.vcf")) == tmp_path / "sample"
    assert _list_item_out_dir(tmp_path, Path("sample.vcf.gz")) == tmp_path / "sample"


def test_impute_requires_input_or_input_list_but_not_both(capsys):
    from my_impute.cli import main

    missing = main(["impute", "--out", "output"])
    both = main(
        [
            "impute",
            "--input",
            "sample.vcf",
            "--input-list",
            "input_list.txt",
            "--out",
            "output",
        ]
    )

    assert missing == 2
    assert both == 2
    captured = capsys.readouterr()
    assert "argument --input-list: not allowed with argument --input" in captured.err


def test_parse_vcf_sample_accepts_mtdna_aliases_without_htslib_noise(tmp_path, capfd):
    import numpy as np

    from cli.impute import _encode_base, parse_vcf_sample

    vcf_path = tmp_path / "minimal_header.vcf"
    vcf_path.write_text(
        "##fileformat=VCFv4.2\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSample_01\n"
        "chrM\t16\t.\tA\tT\t.\tPASS\tAC=1;AN=2\tGT\t1/1\n"
        "MT\t41\t.\tC\tG\t.\tPASS\tAC=1;AN=2\tGT\t1/1\n"
        "chr26\t52\t.\tT\tC\t.\tPASS\tAC=1;AN=2\tGT\t1/1\n"
        "26\t73\t.\tG\tA\t.\tPASS\tAC=1;AN=2\tGT\t1/1\n",
        encoding="utf-8",
    )

    observed = parse_vcf_sample(
        vcf_path,
        "Sample_01",
        np.array([16, 41, 52, 73], dtype=np.int64),
    )

    captured = capfd.readouterr()
    assert observed == {
        16: _encode_base("T"),
        41: _encode_base("G"),
        52: _encode_base("C"),
        73: _encode_base("A"),
    }
    assert "[W::" not in captured.err
    assert "[E::" not in captured.err
