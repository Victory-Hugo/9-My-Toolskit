from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import logging
import os
import shutil
import sys
from pathlib import Path

import yaml

from my_impute import __version__
from my_impute.resources import (
    BUILD_CONFIG_PATH,
    DEFAULT_CONFIG_PATH,
    EXAMPLE_VCF_PATH,
    PANEL_DIR,
    RCRS_FASTA_PATH,
    check_panel,
)
from my_impute.ui import UI, ColoredHelpFormatter


def _vcf_stem(path: Path) -> str:
    name = path.name
    if name.endswith(".vcf.gz"):
        return name[:-7]
    if name.endswith(".vcf"):
        return name[:-4]
    return path.stem


def _list_item_out_dir(out_root: Path, input_vcf: Path) -> Path:
    return out_root / _vcf_stem(input_vcf)


def _read_input_list(path: Path) -> list[Path]:
    list_path = Path(path).expanduser().resolve()
    inputs: list[Path] = []
    with open(list_path, encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            input_path = Path(line).expanduser()
            if not input_path.is_absolute():
                input_path = list_path.parent / input_path
            inputs.append(input_path.resolve())
    return inputs


def _auto_jobs(input_count: int, requested_jobs: int | None) -> int:
    if requested_jobs is not None:
        return max(1, requested_jobs)
    return max(1, min(input_count, os.cpu_count() or 1))


def _copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _write_config(args: argparse.Namespace) -> int:
    ui = UI()
    target = Path(args.write).expanduser()
    _copy_file(DEFAULT_CONFIG_PATH, target)
    ui.ok(f"已写出默认配置：{target}")
    return 0


def _check_panel(args: argparse.Namespace) -> int:
    ui = UI()
    report = check_panel(args.panel)
    ui.panel_report(
        str(report.panel_dir),
        report.present,
        report.missing,
        report.optional_present,
        report.optional_missing,
    )
    if report.ok:
        ui.ok("panel check passed")
        return 0
    ui.error("panel 文件不完整，请检查上表中的 missing 项。")
    return 2


def _example(args: argparse.Namespace) -> int:
    ui = UI()
    out_dir = Path(args.out).expanduser()
    input_vcf = out_dir / "input" / "example.vcf"
    config_path = out_dir / "config" / "default.yaml"
    output_dir = out_dir / "output"
    _copy_file(EXAMPLE_VCF_PATH, input_vcf)
    _copy_file(DEFAULT_CONFIG_PATH, config_path)
    run_script = out_dir / "run_example.sh"
    run_script.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "my-impute impute \\\n"
        f"  --input {input_vcf} \\\n"
        f"  --out {output_dir} \\\n"
        f"  --config {config_path}\n",
        encoding="utf-8",
    )
    run_script.chmod(0o755)
    ui.ok(f"示例已写出：{out_dir}")
    if args.no_run:
        return 0
    return _impute(
        argparse.Namespace(
            input=input_vcf,
            input_list=None,
            out=output_dir,
            panel=None,
            config=config_path,
            rcrs_fasta=None,
            ancestral_only=True,
            no_ancestral_only=False,
            min_posterior_vcf=0.60,
            jobs=None,
        ),
        _ui=ui,
    )


def _load_config(path: Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return data


def _write_runtime_config(
    base_config: Path,
    rcrs_fasta: Path,
    min_posterior_vcf: float,
    ancestral_only: bool,
    out_dir: Path,
) -> Path:
    cfg = _load_config(base_config)
    cfg.setdefault("project", {})["base_dir"] = str(base_config.parent.parent)
    cfg.setdefault("data", {})["rcrs_fasta"] = str(rcrs_fasta)
    runtime = cfg.setdefault("runtime", {})
    runtime["min_posterior_vcf"] = float(min_posterior_vcf)
    runtime["ancestral_only"] = bool(ancestral_only)
    temp_dir = out_dir / ".my-impute"
    temp_dir.mkdir(parents=True, exist_ok=True)
    runtime_config = temp_dir / "runtime.yaml"
    runtime_config.write_text(
        yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return runtime_config


def _count_vcf_samples(input_vcf: Path) -> int:
    from cli.impute import open_variant_file_quietly

    with open_variant_file_quietly(input_vcf) as vcf:
        return len(list(vcf.header.samples))


def _run_single_impute(
    panel_dir: Path,
    input_vcf: Path,
    out_dir: Path,
    runtime_config: Path,
    ancestral_only: bool,
) -> None:
    from cli.impute import impute

    impute(
        panel_dir.resolve(),
        input_vcf.resolve(),
        out_dir.resolve(),
        runtime_config,
        ancestral_only=ancestral_only,
    )


def _run_list_worker(
    panel_dir: str,
    input_vcf: str,
    out_dir: str,
    runtime_config: str,
    ancestral_only: bool,
) -> str:
    logging.disable(logging.CRITICAL)
    from cli.impute import impute

    impute(
        Path(panel_dir),
        Path(input_vcf),
        Path(out_dir),
        Path(runtime_config),
        ancestral_only=ancestral_only,
    )
    return input_vcf


def _run_input_list(
    panel_dir: Path,
    input_vcfs: list[Path],
    out_dir: Path,
    runtime_config: Path,
    ancestral_only: bool,
    jobs: int,
) -> None:
    from cli.impute import configure_runtime_logging, set_runtime_progress

    configure_runtime_logging(stream=sys.stdout)
    logger = logging.getLogger(__name__)
    set_runtime_progress(0, len(input_vcfs))
    logger.info(f"Batch inputs: {len(input_vcfs)}, jobs={jobs}")

    if jobs == 1:
        for index, input_vcf in enumerate(input_vcfs, start=1):
            logger.info(f"Processing VCF: {input_vcf}")
            _run_single_impute(
                panel_dir,
                input_vcf,
                _list_item_out_dir(out_dir, input_vcf),
                runtime_config,
                ancestral_only,
            )
            set_runtime_progress(index, len(input_vcfs))
            logger.info(f"VCF done: {input_vcf}")
        return

    done = 0
    with ProcessPoolExecutor(max_workers=jobs) as executor:
        futures = {
            executor.submit(
                _run_list_worker,
                str(panel_dir.resolve()),
                str(input_vcf.resolve()),
                str(_list_item_out_dir(out_dir, input_vcf).resolve()),
                str(runtime_config.resolve()),
                ancestral_only,
            ): input_vcf
            for input_vcf in input_vcfs
        }
        for future in as_completed(futures):
            input_vcf = futures[future]
            try:
                future.result()
            except Exception:
                logger.exception(f"VCF failed: {input_vcf}")
                raise
            done += 1
            set_runtime_progress(done, len(input_vcfs))
            logger.info(f"VCF done: {input_vcf}")


def _impute(args: argparse.Namespace, _ui: UI | None = None) -> int:
    panel_dir = Path(args.panel).expanduser() if args.panel else PANEL_DIR
    input_vcf = Path(args.input).expanduser() if args.input else None
    input_list = Path(args.input_list).expanduser() if args.input_list else None
    out_dir = Path(args.out).expanduser()
    config_path = Path(args.config).expanduser() if args.config else DEFAULT_CONFIG_PATH
    rcrs_fasta = Path(args.rcrs_fasta).expanduser() if args.rcrs_fasta else RCRS_FASTA_PATH
    ancestral_only = args.ancestral_only and not args.no_ancestral_only

    from cli.impute import configure_runtime_logging, set_runtime_progress

    configure_runtime_logging(stream=sys.stdout)
    set_runtime_progress(0, 1)
    logger = logging.getLogger(__name__)
    logger.info("MY-Impute run started")
    logger.info(f"Input: {input_vcf if input_vcf else input_list}")
    logger.info(f"Output: {out_dir}")
    logger.info(f"Panel: {panel_dir}")
    logger.info(f"Mode: {'ancestral-only' if ancestral_only else 'sample+ancestral'}")

    if input_vcf and not input_vcf.exists():
        logger.error(f"Input VCF not found: {input_vcf}")
        return 2
    if input_list and not input_list.exists():
        logger.error(f"Input list not found: {input_list}")
        return 2
    panel_report = check_panel(panel_dir)
    if not panel_report.ok:
        logger.error(f"Panel file missing: {panel_report.missing[0]}")
        return 2
    if not rcrs_fasta.exists():
        logger.error(f"rCRS FASTA not found: {rcrs_fasta}")
        return 2

    runtime_config = _write_runtime_config(
        config_path,
        rcrs_fasta.resolve(),
        args.min_posterior_vcf,
        ancestral_only,
        out_dir,
    )
    if input_list:
        input_vcfs = _read_input_list(input_list)
        if not input_vcfs:
            logger.error(f"Input list is empty: {input_list}")
            return 2
        missing = [path for path in input_vcfs if not path.exists()]
        if missing:
            logger.error(f"Input VCF not found: {missing[0]}")
            return 2
        _run_input_list(
            panel_dir.resolve(),
            input_vcfs,
            out_dir.resolve(),
            runtime_config,
            ancestral_only,
            _auto_jobs(len(input_vcfs), args.jobs),
        )
    else:
        assert input_vcf is not None
        _run_single_impute(
            panel_dir.resolve(),
            input_vcf.resolve(),
            out_dir.resolve(),
            runtime_config,
            ancestral_only,
        )
    set_runtime_progress(1, 1)
    logger.info(f"Run completed: {out_dir}")
    return 0


def _calibrate(args: argparse.Namespace) -> int:
    ui = UI()
    panel_dir = Path(args.panel).expanduser() if args.panel else PANEL_DIR
    work_dir = Path(args.out).expanduser()
    config_path = Path(args.config).expanduser() if args.config else DEFAULT_CONFIG_PATH
    rcrs_fasta = Path(args.rcrs_fasta).expanduser() if args.rcrs_fasta else RCRS_FASTA_PATH
    calibrator_out = (
        Path(args.calibrator_out).expanduser()
        if args.calibrator_out
        else panel_dir / "placement_calibrator.json"
    )
    coverages = [float(c) for c in args.coverages]

    from cli.impute import configure_runtime_logging

    configure_runtime_logging(stream=sys.stdout)
    logger = logging.getLogger(__name__)

    panel_report = check_panel(panel_dir)
    if not panel_report.ok:
        logger.error(f"Panel file missing: {panel_report.missing[0]}")
        return 2
    if not rcrs_fasta.exists():
        logger.error(f"rCRS FASTA not found: {rcrs_fasta}")
        return 2

    runtime_config = _write_runtime_config(
        config_path,
        rcrs_fasta.resolve(),
        min_posterior_vcf=0.60,
        ancestral_only=True,
        out_dir=work_dir,
    )

    from my_impute.calibrate import run_calibrate

    out_path = run_calibrate(
        panel_dir=panel_dir.resolve(),
        work_dir=work_dir.resolve(),
        config_path=runtime_config,
        rcrs_fasta=rcrs_fasta.resolve(),
        calibrator_out=calibrator_out.resolve(),
        coverages=coverages,
        max_samples=args.max_samples,
        seed=args.seed,
    )
    ui.ok(f"校准器已写出：{out_path}")
    ui.ok("impute 将在该面板上自动加载它（placement_report.json 会含 calibrated_posterior）。")
    return 0


def _build_panel(args: argparse.Namespace) -> int:
    from cli.build_panel import main as build_panel_main

    argv = ["--config", args.config, "--out", args.out]
    if args.check:
        argv.append("--check")
        if args.panel:
            argv.extend(["--panel", args.panel])
    return build_panel_main(argv)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="my-impute",
        description=(
            "MY-Impute - tree-aware mtDNA imputation.\n"
            "MY-Impute —— 基于系统发育树的线粒体 DNA 填补工具。"
        ),
        epilog=(
            "常用示例 / Examples:\n"
            "  my-impute check-panel\n"
            "  my-impute impute --input sample.vcf.gz --out output/\n"
            "  my-impute impute --input sample.vcf.gz --out output/ --min-posterior-vcf 0\n"
        ),
        formatter_class=ColoredHelpFormatter,
    )
    parser.add_argument(
        "-V", "--version", action="version", version=f"MY-Impute v{__version__}",
        help="显示版本号并退出 / show version and exit",
    )

    subparsers = parser.add_subparsers(
        dest="command", title="子命令 / commands", metavar="<command>"
    )

    check = subparsers.add_parser(
        "check-panel",
        help="检查 panel 是否完整 / check panel integrity",
        formatter_class=ColoredHelpFormatter,
    )
    check.add_argument(
        "--panel", default=None,
        help="panel 目录，默认用内置 panel / panel dir; defaults to bundled panel",
    )
    check.set_defaults(func=_check_panel)

    config = subparsers.add_parser(
        "config",
        help="写出默认配置模板 / write default config template",
        formatter_class=ColoredHelpFormatter,
    )
    config.add_argument(
        "--write", required=True, help="输出 YAML 路径 / output YAML path"
    )
    config.set_defaults(func=_write_config)

    impute_parser = subparsers.add_parser(
        "impute",
        help="对 VCF 样本执行 mtDNA 填补 / impute mtDNA for VCF samples",
        formatter_class=ColoredHelpFormatter,
    )
    input_group = impute_parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument(
        "--input",
        help="输入 VCF/VCF.GZ，rCRS 坐标 / input VCF/VCF.GZ in rCRS coordinates",
    )
    input_group.add_argument(
        "--input-list",
        help="输入 VCF 列表，每行一个路径 / input VCF list, one path per line",
    )
    impute_parser.add_argument(
        "--out", required=True, help="输出根目录 / output root dir"
    )
    impute_parser.add_argument(
        "--panel", default=None,
        help="panel 目录，默认用内置 panel / panel dir; defaults to bundled panel",
    )
    impute_parser.add_argument(
        "--config", default=None,
        help="配置 YAML，默认用内置 GP0.60 配置 / config YAML; defaults to bundled GP0.60 config",
    )
    impute_parser.add_argument(
        "--rcrs-fasta", default=None,
        help="rCRS FASTA，默认用内置文件 / rCRS FASTA; defaults to bundled file",
    )
    impute_parser.add_argument(
        "--min-posterior-vcf",
        type=float,
        default=0.60,
        help="写入 VCF ALT 的最低 GP，默认 0.60，设 0 恢复旧行为 / "
             "min GP to emit ALT to VCF; default 0.60, set 0 for legacy behavior",
    )
    impute_parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        help="input-list 并行任务数，默认自动 / parallel jobs for input-list; default auto",
    )
    impute_parser.add_argument(
        "--ancestral-only",
        action="store_true",
        default=True,
        help="仅用祖先序列边缘化填补，默认开启 / ancestral-only marginalized imputation (default on)",
    )
    impute_parser.add_argument(
        "--no-ancestral-only",
        action="store_true",
        help="关闭 ancestral-only，改用样本+祖先面板 / disable ancestral-only, use sample + ancestral panel",
    )
    impute_parser.set_defaults(func=_impute)

    build_panel = subparsers.add_parser(
        "build-panel",
        help="高级：构建或检查 panel / advanced: build or check panel",
        formatter_class=ColoredHelpFormatter,
    )
    build_panel.add_argument(
        "--config", default=str(BUILD_CONFIG_PATH),
        help="panel 构建配置 / panel build config",
    )
    build_panel.add_argument(
        "--out", default="panel",
        help="panel 输出目录 / panel output dir",
    )
    build_panel.add_argument(
        "--check", action="store_true", help="检查已有 panel / check existing panel"
    )
    build_panel.add_argument(
        "--panel", default=None,
        help="--check 时指定 panel 目录 / panel dir for --check",
    )
    build_panel.set_defaults(func=_build_panel)

    calibrate = subparsers.add_parser(
        "calibrate",
        help="高级：留出集拟合后验校准器 / advanced: fit posterior calibrator via holdout",
        formatter_class=ColoredHelpFormatter,
    )
    calibrate.add_argument(
        "--panel", default=None,
        help="panel 目录，默认用内置 panel / panel dir; defaults to bundled panel",
    )
    calibrate.add_argument(
        "--out", default="output/calibrate",
        help="留出集中间产物工作目录 / work dir for holdout artifacts",
    )
    calibrate.add_argument(
        "--config", default=None,
        help="impute 配置 YAML，默认内置 C1 配置 / impute config YAML; defaults to bundled C1 config",
    )
    calibrate.add_argument(
        "--rcrs-fasta", default=None,
        help="rCRS FASTA，默认用内置文件 / rCRS FASTA; defaults to bundled file",
    )
    calibrate.add_argument(
        "--calibrator-out", default=None,
        help="校准器输出路径，默认写入 panel 目录 / calibrator output; defaults to panel dir",
    )
    calibrate.add_argument(
        "--coverages", nargs="+", default=["0.1", "0.3", "0.7"],
        help="留出集遮盖后覆盖率列表，默认 0.1 0.3 0.7 / holdout coverages",
    )
    calibrate.add_argument(
        "--max-samples", type=int, default=2000,
        help="留出集样本上限（控制耗时），0=全部，默认 2000 / holdout sample cap; 0=all",
    )
    calibrate.add_argument(
        "--seed", type=int, default=0,
        help="留出集抽样与遮盖随机种子，默认 0 / RNG seed",
    )
    calibrate.set_defaults(func=_calibrate)

    return parser


def main(argv: list[str] | None = None) -> int:
    # 每次运行都先打印进化树 banner（UI），非 TTY/无 UTF-8 自动降级。
    UI().banner(__version__)
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    try:
        return int(args.func(args))
    except BrokenPipeError:
        return 1
    except Exception as exc:
        if getattr(args, "command", None) == "impute":
            logging.getLogger(__name__).error(str(exc))
        else:
            UI().error(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
