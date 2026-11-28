"""
impute/resolve_placement.py
C3：按后验置信度确定最深可分辨层级，输出置位报告。

术语
----
full      : top_candidate_weight >= threshold_full，可报到完整节点层
meso      : 候选节点共享中层单倍群（如 A2），报到 meso 层
macro     : 候选节点共享宏单倍群（如 A），报到 macro 层
unresolved: 候选跨宏单倍群，弃权不报

输出字段（placement_report.json）
-----------------------------------
  resolved_node       : 该层级对应的节点 ID（或单倍群标签）
  resolved_level      : "full" / "meso" / "macro" / "unresolved"
  placement_posterior : 该层级对应的后验权重（top 候选权重，原始未校准）
  calibrated_posterior: top1_posterior 经 C3 校准器矫正后的可信概率（无校准器=原值）
  top1_node           : top-1 候选节点 ID（无论层级）
  top1_posterior      : top-1 候选权重
  candidate_count     : 候选节点总数
"""

import json
import logging
from pathlib import Path

import numpy as np

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


# ── C3 后验校准器（生产侧权威实现，纯 numpy） ────────────────────────────────
# 校准器 JSON 由评估侧 knn_compare.calibrate_placement 拟合生成。

def load_calibrator(path) -> dict:
    """加载校准器 JSON；文件不存在返回 identity（不改动权重）。"""
    path = Path(path)
    if not path.exists():
        return {"method": "identity"}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def apply_calibrator(calibrator: dict, weight):
    """
    将原始 top_candidate_weight 映射为校准后概率。
    标量输入返回 float；array-like 输入返回同形 ndarray。
    """
    scalar = np.ndim(weight) == 0
    w = np.atleast_1d(np.asarray(weight, dtype=float))
    method = calibrator.get("method", "identity")

    if method == "isotonic":
        x = np.asarray(calibrator["isotonic"]["x"], dtype=float)
        y = np.asarray(calibrator["isotonic"]["y"], dtype=float)
        out = np.interp(w, x, y)
    elif method == "platt":
        a = calibrator["platt"]["a"]
        b = calibrator["platt"]["b"]
        out = 1.0 / (1.0 + np.exp(-(a * w + b)))
    else:  # identity / 未知
        out = w.copy()

    out = np.clip(out, 0.0, 1.0)
    return float(out[0]) if scalar else out


def _macro_haplogroup(node_id: str) -> str:
    node = str(node_id).strip()
    return node[:1].upper() if node else ""


def _meso_haplogroup(node_id: str) -> str:
    node = str(node_id).strip().upper()
    if not node:
        return ""
    prefix = []
    seen_digit = False
    for char in node:
        if char.isalpha() and not seen_digit:
            prefix.append(char)
        elif char.isdigit():
            prefix.append(char)
            seen_digit = True
        else:
            break
    return "".join(prefix) or node[:1]


def _shared_values(strings: list[str]) -> bool:
    clean = [s for s in strings if s]
    return bool(clean) and len(set(clean)) == 1


def resolve_placement(
    candidate_indices: np.ndarray,
    candidate_weights: np.ndarray,
    node_ids: np.ndarray,
    threshold_full: float = 0.8,
    calibrator: dict | None = None,
) -> dict:
    """
    C3：根据候选节点集合确定最深可分辨层级与置位节点。

    参数
    ----
    candidate_indices : (k,) int，候选节点在 node_ids 中的行索引（按权重降序）
    candidate_weights : (k,) float，softmax 权重（和为 1）
    node_ids          : (n_nodes,) 全体节点 ID（字符串数组）
    threshold_full    : top_weight 满足此值时视为全分辨（默认 0.8）
    calibrator        : C3 后验校准器（load_calibrator 返回值）；None=不校准

    返回
    ----
    dict with:
      resolved_node       : str
      resolved_level      : "full" | "meso" | "macro" | "unresolved"
      placement_posterior : float（原始未校准）
      calibrated_posterior: float（校准后概率，无校准器=原值）
      top1_node           : str
      top1_posterior      : float
      candidate_count     : int
    """
    if len(candidate_indices) == 0:
        return {
            "resolved_node":       "",
            "resolved_level":      "unresolved",
            "placement_posterior": 0.0,
            "calibrated_posterior": 0.0,
            "top1_node":           "",
            "top1_posterior":      0.0,
            "candidate_count":     0,
        }

    cand_node_ids = [str(node_ids[i]) for i in candidate_indices]
    top1_node = cand_node_ids[0]
    top1_weight = float(candidate_weights[0])

    # 判定层级
    if top1_weight >= threshold_full:
        level = "full"
        resolved_node = top1_node
    else:
        meso_ids = [_meso_haplogroup(nid) for nid in cand_node_ids]
        macro_ids = [_macro_haplogroup(nid) for nid in cand_node_ids]

        if _shared_values(meso_ids):
            level = "meso"
            resolved_node = meso_ids[0]
        elif _shared_values(macro_ids):
            level = "macro"
            resolved_node = macro_ids[0]
        else:
            level = "unresolved"
            resolved_node = ""

    calibrated = (
        apply_calibrator(calibrator, top1_weight)
        if calibrator is not None
        else top1_weight
    )

    return {
        "resolved_node":       resolved_node,
        "resolved_level":      level,
        "placement_posterior": top1_weight,
        "calibrated_posterior": calibrated,
        "top1_node":           top1_node,
        "top1_posterior":      top1_weight,
        "candidate_count":     len(candidate_indices),
    }


def write_placement_report(placement: dict, out_dir: Path) -> None:
    """将置位报告写入 placement_report.json。"""
    out_path = out_dir / "placement_report.json"
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(placement, fh, ensure_ascii=False, indent=2)
    logger.debug(
        f"置位报告：{placement['resolved_level']} → {placement['resolved_node']!r} "
        f"（后验 {placement['placement_posterior']:.3f}）"
    )
