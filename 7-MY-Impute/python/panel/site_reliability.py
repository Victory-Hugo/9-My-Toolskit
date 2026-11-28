"""
panel/site_reliability.py
生成不可靠位点表 site_reliability.tsv。

默认使用手册第四节的内置黑名单；
若提供 TSV 配置文件则使用该文件覆盖。
"""

import sys
import argparse
import logging
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# 内置黑名单（未提供 TSV 配置时使用）
_DEFAULT_UNRELIABLE_RANGES = [
    (303, 315, "poly-C控制区热点"),
    (515, 524, "poly-C控制区热点"),
    (16180, 16193, "poly-C控制区热点"),
]
_DEFAULT_UNRELIABLE_SINGLE = [
    (3107, "常见比对问题位点（rCRS人工插入N）"),
]


def load_unreliable_from_tsv(tsv_path: str | Path) -> set[int]:
    """
    从 TSV 文件加载不可靠位点集合。
    TSV 格式：pos, reliable, reason（tab 分隔，含表头）
    """
    df = pd.read_csv(tsv_path, sep="\t")
    unreliable = set(df.loc[~df["reliable"].astype(bool), "pos"].tolist())
    logger.info(f"从 {tsv_path} 加载不可靠位点：{len(unreliable)} 个")
    return unreliable


def build_site_reliability(
    site_positions: list[int] | None = None,
    unreliable_tsv: str | Path | None = None,
) -> pd.DataFrame:
    """
    构建位点可靠性表。

    参数
    ----
    site_positions : 需要评估的位点列表（1-based rCRS）；
                     若为 None，则生成完整 1-16569 的表。
    unreliable_tsv : 不可靠位点配置文件路径；若为 None 则使用内置黑名单。

    返回
    ----
    DataFrame：pos, reliable (bool), reason (str)
    """
    if unreliable_tsv and Path(unreliable_tsv).exists():
        unreliable_set = load_unreliable_from_tsv(unreliable_tsv)
        reasons: dict[int, str] = {}
        df_cfg = pd.read_csv(unreliable_tsv, sep="\t")
        for _, row in df_cfg.iterrows():
            if not row["reliable"]:
                reasons[int(row["pos"])] = str(row["reason"])
    else:
        unreliable_set = set()
        reasons: dict[int, str] = {}
        for start, end, reason in _DEFAULT_UNRELIABLE_RANGES:
            for p in range(start, end + 1):
                unreliable_set.add(p)
                reasons[p] = reason
        for p, reason in _DEFAULT_UNRELIABLE_SINGLE:
            unreliable_set.add(p)
            reasons[p] = reason

    if site_positions is None:
        site_positions = list(range(1, 16570))

    records = []
    for pos in site_positions:
        if pos in unreliable_set:
            records.append({"pos": pos, "reliable": False, "reason": reasons.get(pos, "")})
        else:
            records.append({"pos": pos, "reliable": True, "reason": ""})

    df = pd.DataFrame(records)
    n_unreliable = (~df["reliable"]).sum()
    logger.info(
        f"位点可靠性表：{len(df)} 个位点，"
        f"不可靠 {n_unreliable} 个（{n_unreliable/len(df)*100:.1f}%）"
    )
    return df


def save_site_reliability(df: pd.DataFrame, out_dir: str | Path) -> Path:
    """保存位点可靠性表到 TSV"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "site_reliability.tsv"
    df.to_csv(out_path, sep="\t", index=False)
    logger.info(f"位点可靠性表已保存：{out_path}")
    return out_path


def get_reliable_mask(site_positions: list[int], unreliable_tsv: str | Path | None = None) -> pd.Series | None:
    """
    快捷函数：返回 bool 数组，True = 可靠位点。
    供打分模块直接调用。
    """
    df = build_site_reliability(site_positions, unreliable_tsv)
    return df.set_index("pos")["reliable"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成位点可靠性表 site_reliability.tsv")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument(
        "--tsv", default=None, help="不可靠位点配置 TSV（可选，默认使用内置黑名单）"
    )
    args = parser.parse_args(argv)

    df = build_site_reliability(unreliable_tsv=args.tsv)
    save_site_reliability(df, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
