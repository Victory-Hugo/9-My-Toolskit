"""MY-Impute 控制台 UI 与彩色输出。

调色板与图标参考 console_ui.sh，彩色帮助/日志方案参考 seqmagick2，
并个性化为 mtDNA 填补主题（进化树 logo、填补阶段提示）。

颜色带 TTY / NO_COLOR / TERM=dumb 检测，非终端自动降级为无色；
Unicode 图标带 UTF-8 检测，非 UTF-8 环境回退为 ASCII。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Iterable


# --------------------------------------------------------------------------- #
# 终端能力检测
# --------------------------------------------------------------------------- #
def _supports_color(stream) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def _supports_unicode() -> bool:
    if os.environ.get("MY_IMPUTE_ASCII_ONLY"):
        return False
    enc = (getattr(sys.stdout, "encoding", None) or "").lower()
    return "utf" in enc


_USE_COLOR = _supports_color(sys.stdout)
_USE_UNICODE = _supports_unicode()


# --------------------------------------------------------------------------- #
# 调色板（256 色，对齐 console_ui.sh）
# --------------------------------------------------------------------------- #
class C:
    RESET = "\033[0m" if _USE_COLOR else ""
    BOLD = "\033[1m" if _USE_COLOR else ""
    DIM = "\033[2m" if _USE_COLOR else ""
    BLUE = "\033[38;5;39m" if _USE_COLOR else ""
    CYAN = "\033[38;5;45m" if _USE_COLOR else ""
    GREEN = "\033[38;5;42m" if _USE_COLOR else ""
    YELLOW = "\033[38;5;220m" if _USE_COLOR else ""
    RED = "\033[38;5;196m" if _USE_COLOR else ""
    MAGENTA = "\033[38;5;141m" if _USE_COLOR else ""
    WHITE = "\033[38;5;255m" if _USE_COLOR else ""


if _USE_UNICODE:
    ICON_INFO, ICON_OK, ICON_WARN, ICON_ERROR, ICON_STAGE = "•", "✔", "⚠", "✖", "▶"
    RULE_CHAR, EDGE = "─", "│"
else:
    ICON_INFO, ICON_OK, ICON_WARN, ICON_ERROR, ICON_STAGE = "*", "+", "!", "x", ">"
    RULE_CHAR, EDGE = "-", "|"


def _c(color: str, text: str) -> str:
    if not color:
        return text
    return f"{color}{text}{C.RESET}"


# mtDNA 填补主题进化树 logo
_LOGO_UNICODE = [
    (C.CYAN + C.BOLD, "              ┌─● A"),
    (C.CYAN + C.BOLD, "          ┌───┤"),
    (C.BLUE + C.BOLD, "      ┌───┤   └─● B"),
    (C.BLUE + C.BOLD, "  ┌───┤"),
    (C.MAGENTA + C.BOLD, "──┤   │       ┌─● ?  "),
    (C.MAGENTA + C.BOLD, "  │   └───────┤"),
    (C.BLUE + C.BOLD, "──┤           └─● D"),
    (C.CYAN + C.BOLD, "  │"),
    (C.CYAN + C.BOLD, "  └─────────────┬─● X"),
    (C.MAGENTA + C.BOLD, "                └─● Y"),
]
_LOGO_ASCII = [
    "              ,---o A",
    "          ,---|",
    "      ,---|   '-o B",
    "  ,---|",
    "--|   |       ,-o ? ",
    "  |   '-------|",
    "--|           '-o D",
    "  |",
    "  '-------------,-o X",
    "                '-o Y",
]


class UI:
    def __init__(self) -> None:
        self.width = 72

    # -- 基础输出 ---------------------------------------------------------- #
    def print(self, message: str = "") -> None:
        print(message)

    def _line(self, color: str, label: str, message: str, stream=None) -> None:
        stream = stream or sys.stdout
        if color:
            stream.write(f"{color}[{label}]{C.RESET} {message}\n")
        else:
            stream.write(f"[{label}] {message}\n")

    def info(self, message: str) -> None:
        self._line(C.CYAN, "INFO", message)

    def ok(self, message: str) -> None:
        self._line(C.GREEN, f" {ICON_OK} ", message)

    def warn(self, message: str) -> None:
        self._line(C.YELLOW, "WARN", message)

    def error(self, message: str) -> None:
        self._line(C.RED, f" {ICON_ERROR} ", message, stream=sys.stderr)

    # -- 结构化输出 -------------------------------------------------------- #
    def rule(self) -> None:
        print(_c(C.DIM, RULE_CHAR * self.width))

    def banner(self, version: str) -> None:
        print()
        if _USE_UNICODE:
            for color, text in _LOGO_UNICODE:
                print(_c(color, text))
        else:
            for text in _LOGO_ASCII:
                print(text)
        print()
        title = _c(C.BOLD + C.CYAN, "MY-Impute")
        sub = _c(C.DIM, f"tree-aware mtDNA imputation · v{version}")
        print(f"{title}  {sub}")
        self.rule()

    def section(self, title: str, subtitle: str = "") -> None:
        self.rule()
        print(f"{_c(C.BOLD + C.BLUE, EDGE)} {_c(C.BOLD + C.BLUE, title)}")
        if subtitle:
            print(f"{_c(C.DIM, EDGE)} {subtitle}")
        self.rule()

    def stage_start(self, step: str, title: str) -> None:
        print(f"{_c(C.MAGENTA + C.BOLD, ICON_STAGE)} {_c(C.BOLD, step)} | {title}")

    def stage_end(self, step: str, title: str) -> None:
        self.ok(f"Completed | {step} | {title}")

    def kv(self, key: str, value: str) -> None:
        print(f"  {_c(C.BOLD, f'{key:<12}')} {value}")

    def summary_line(self, label: str, value: str) -> None:
        print(f"{_c(C.DIM, ICON_INFO)} {label} {_c(C.BOLD, value)}")

    def panel_report(
        self,
        panel_dir: str,
        present: Iterable[str],
        missing: Iterable[str],
        optional_present: Iterable[str] = (),
        optional_missing: Iterable[str] = (),
    ) -> None:
        self.section("MY-Impute panel", panel_dir)
        for name in present:
            print(f"  {_c(C.GREEN, ICON_OK)} {name}")
        for name in missing:
            print(f"  {_c(C.RED, ICON_ERROR)} {_c(C.RED, name)}  (missing)")
        for name in optional_present:
            print(f"  {_c(C.GREEN, ICON_OK)} {name}  (optional)")
        for name in optional_missing:
            print(f"  {_c(C.YELLOW, '-')} {name}  (optional, not built)")


# --------------------------------------------------------------------------- #
# 彩色 argparse 帮助（参考 seqmagick2）
# --------------------------------------------------------------------------- #
class ColoredHelpFormatter(argparse.RawDescriptionHelpFormatter):
    def start_section(self, heading):
        return super().start_section(
            _c(C.CYAN + C.BOLD, heading) if heading else heading
        )

    def _format_usage(self, usage, actions, groups, prefix):
        text = super()._format_usage(usage, actions, groups, prefix)
        return _c(C.YELLOW, text) if _USE_COLOR else text

    def _format_action_invocation(self, action):
        text = super()._format_action_invocation(action)
        if not _USE_COLOR:
            return text
        color = C.MAGENTA if not action.option_strings else C.GREEN
        return _c(color, text)


# --------------------------------------------------------------------------- #
# 彩色日志（参考 seqmagick2）—— 供 cli/impute.py 的进度日志使用
# --------------------------------------------------------------------------- #
_LEVEL_COLOR = {
    logging.DEBUG: C.CYAN,
    logging.INFO: C.GREEN,
    logging.WARNING: C.YELLOW,
    logging.ERROR: C.RED,
    logging.CRITICAL: C.RED + C.BOLD,
}


class ColoredLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        color = _LEVEL_COLOR.get(record.levelno, "")
        return _c(color, msg) if color else msg


def install_colored_logging(logger: logging.Logger) -> None:
    """把 logger 的输出替换为彩色 handler（幂等）。"""
    formatter = ColoredLogFormatter("%(levelname)s %(message)s")
    if logger.handlers:
        for handler in logger.handlers:
            handler.setFormatter(formatter)
    else:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        logger.addHandler(handler)
