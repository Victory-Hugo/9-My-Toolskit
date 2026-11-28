"""
panel/parse_branch_mutations.py
解析每个节点的 mutations 字符串，生成分支突变表 branch_mutations.parquet。

支持的 token 格式（以 PhyloTree 规范为准）：
  - 替换: A235G、C16519T（ref + pos + alt，碱基为 ACGT）
  - 回复突变: A235G! 或 !A235G（末尾/首部感叹号）
  - 删除: 523d、523del
  - 插入: 309.1C、16193.1A（pos.rank + base）
  - 忽略: 其他不符合上述格式的 token（记录到日志）
"""

import sys
import re
import json
import argparse
import logging
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# 替换/回复突变：可选感叹号 + 碱基 + 数字 + 碱基（+ 可选感叹号）
_RE_SUB = re.compile(
    r"^(!?)([ACGT])(\d+)([ACGT])(!?)$", re.IGNORECASE
)
# 删除：数字 + d 或 del
_RE_DEL = re.compile(r"^(\d+)d(?:el)?$", re.IGNORECASE)
# 插入：数字.rank + 碱基
_RE_INS = re.compile(r"^(\d+)\.(\d+)([ACGT])$", re.IGNORECASE)


def parse_mutation_token(token: str, node_id: str) -> dict | None:
    """
    解析单个 mutation token。

    返回 dict（含 pos, ref, alt, type, raw_token）或 None（不识别时）。
    """
    raw = token.strip()
    if not raw:
        return None

    # --- 替换 / 回复突变 ---
    m = _RE_SUB.match(raw)
    if m:
        prefix_bang, ref, pos_str, alt, suffix_bang = m.groups()
        is_back = bool(prefix_bang or suffix_bang)
        return {
            "node_id": node_id,
            "pos": int(pos_str),
            "ref": ref.upper(),
            "alt": alt.upper(),
            "type": "back" if is_back else "sub",
            "raw_token": raw,
        }

    # --- 删除 ---
    m = _RE_DEL.match(raw)
    if m:
        return {
            "node_id": node_id,
            "pos": int(m.group(1)),
            "ref": "-",
            "alt": "del",
            "type": "del",
            "raw_token": raw,
        }

    # --- 插入 ---
    m = _RE_INS.match(raw)
    if m:
        pos_str, rank_str, base = m.groups()
        return {
            "node_id": node_id,
            # 插入位点记为小数位（实际坐标在 pos.rank 之后）
            "pos": int(pos_str),
            "ref": "ins",
            "alt": base.upper(),
            "type": "ins",
            "raw_token": raw,
        }

    # 无法识别
    logger.debug(f"节点 {node_id}：无法解析 token '{raw}'，已跳过")
    return None


def parse_branch_mutations(json_path: str | Path) -> pd.DataFrame:
    """
    遍历所有节点，解析 mutations 字段，汇总为 DataFrame。

    返回 DataFrame，列：node_id, pos, ref, alt, type, raw_token
    """
    json_path = Path(json_path)
    logger.info(f"读取系统发育树 JSON：{json_path}")

    with open(json_path, encoding="utf-8") as fh:
        tree = json.load(fh)

    haplogroups: dict = tree["haplogroups"]
    records = []
    skipped_count = 0

    for node_id, attrs in haplogroups.items():
        mut_str: str = attrs.get("mutations", "")
        if not mut_str:
            continue
        for token in mut_str.split():
            parsed = parse_mutation_token(token, node_id)
            if parsed:
                records.append(parsed)
            else:
                skipped_count += 1

    df = pd.DataFrame(records, columns=["node_id", "pos", "ref", "alt", "type", "raw_token"])
    logger.info(
        f"共解析 {len(df)} 条突变记录，跳过不可识别 token {skipped_count} 个"
    )
    return df


def save_branch_mutations(df: pd.DataFrame, out_dir: str | Path) -> Path:
    """保存分支突变表到 parquet 文件"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "branch_mutations.parquet"
    df.to_parquet(out_path, index=False)
    logger.info(f"分支突变表已保存：{out_path}（{len(df)} 行）")
    return out_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="解析分支突变表 branch_mutations.parquet")
    parser.add_argument("--json", required=True, help="phylotree JSON 路径")
    parser.add_argument("--out", required=True, help="输出目录")
    args = parser.parse_args(argv)

    df = parse_branch_mutations(args.json)
    save_branch_mutations(df, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
