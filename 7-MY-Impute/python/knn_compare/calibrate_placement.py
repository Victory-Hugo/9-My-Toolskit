"""
knn_compare/calibrate_placement.py
C3 后验校准：把 top_candidate_weight 矫正为可信的置位概率。

背景
----
C3 校准曲线（plot_calibration.py）显示 top_candidate_weight 在低区间
（0.1–0.3）系统性过度自信（实际 macro concordance 仅 43–49%）。本模块拟合
一个单调映射 weight → P(correct)，使输出权重可直接作为概率向用户承诺。

方法
----
- Isotonic regression：非参数、保单调，契合"单调但低端偏移"的曲线形状。
- Platt scaling：sigmoid(a·w + b)，参数化基线对照。
- 5-fold 交叉验证诚实评估 ECE / Brier（在留出折预测，避免拟合集自评）。
- 生产校准器在全量数据上重新拟合（覆盖率混合，生产时用户真实覆盖率未知）。

落盘
----
校准器 JSON（默认 panel/placement_calibrator.json）：
  {
    "method": "isotonic",
    "target": "macro_concordant",
    "fit_n_samples": ...,
    "cv_metrics": {"raw": {...}, "isotonic": {...}, "platt": {...}},
    "isotonic": {"x": [...], "y": [...]},
    "platt": {"a": ..., "b": ...}
  }

生产侧用 load_calibrator() + apply_calibrator()（纯 numpy，无 sklearn 依赖）。
"""

import sys
import json
import argparse
import logging
from pathlib import Path

import numpy as np
import pandas as pd

# 校准器应用/加载的权威实现在生产侧 impute.resolve_placement（纯 numpy），
# 评估侧复用之，避免重复与漂移。
from impute.resolve_placement import apply_calibrator, load_calibrator  # noqa: F401

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


# ── 校准指标 ──────────────────────────────────────────────────────────────────

def expected_calibration_error(
    conf: np.ndarray, correct: np.ndarray, n_bins: int = 10
) -> float:
    """Expected Calibration Error：各置信桶 |平均置信 − 实际准确| 的样本加权均值。"""
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(conf)
    for i in range(n_bins):
        lo, hi = bins[i], bins[i + 1]
        if i < n_bins - 1:
            mask = (conf >= lo) & (conf < hi)
        else:
            mask = (conf >= lo) & (conf <= hi)
        m = int(mask.sum())
        if m == 0:
            continue
        avg_conf = float(conf[mask].mean())
        acc = float(correct[mask].mean())
        ece += (m / n) * abs(avg_conf - acc)
    return ece


def max_calibration_error(
    conf: np.ndarray, correct: np.ndarray, n_bins: int = 10
) -> float:
    """Maximum Calibration Error：各桶 |平均置信 − 实际准确| 的最大值。"""
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    mce = 0.0
    for i in range(n_bins):
        lo, hi = bins[i], bins[i + 1]
        if i < n_bins - 1:
            mask = (conf >= lo) & (conf < hi)
        else:
            mask = (conf >= lo) & (conf <= hi)
        if not mask.any():
            continue
        avg_conf = float(conf[mask].mean())
        acc = float(correct[mask].mean())
        mce = max(mce, abs(avg_conf - acc))
    return mce


def brier_score(conf: np.ndarray, correct: np.ndarray) -> float:
    """Brier score：均方误差 mean((conf − correct)^2)，越低越好。"""
    return float(np.mean((conf - correct) ** 2))


def _metrics(conf: np.ndarray, correct: np.ndarray, n_bins: int = 10) -> dict:
    return {
        "ece":   expected_calibration_error(conf, correct, n_bins),
        "mce":   max_calibration_error(conf, correct, n_bins),
        "brier": brier_score(conf, correct),
    }


# ── 校准器拟合（需 sklearn） ──────────────────────────────────────────────────

def _fit_isotonic(w: np.ndarray, y: np.ndarray):
    from sklearn.isotonic import IsotonicRegression
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    iso.fit(w, y)
    return iso


def _fit_platt(w: np.ndarray, y: np.ndarray):
    from sklearn.linear_model import LogisticRegression
    lr = LogisticRegression(C=1e6, solver="lbfgs")
    lr.fit(w.reshape(-1, 1), y)
    return lr


def _isotonic_to_dict(iso) -> dict:
    """提取 isotonic 的阶梯断点，供纯 numpy 复现（np.interp）。"""
    x = np.asarray(iso.X_thresholds_, dtype=float)
    y = np.asarray(iso.y_thresholds_, dtype=float)
    return {"x": x.tolist(), "y": y.tolist()}


def _platt_to_dict(lr) -> dict:
    a = float(lr.coef_[0][0])
    b = float(lr.intercept_[0])
    return {"a": a, "b": b}


# apply_calibrator / load_calibrator 从 impute.resolve_placement 复用（见顶部 import）。


# ── 交叉验证评估 ──────────────────────────────────────────────────────────────

def cross_validate(
    w: np.ndarray, y: np.ndarray, n_folds: int = 5, n_bins: int = 10, seed: int = 0
) -> dict:
    """
    5-fold CV：在留出折上预测 raw / isotonic / platt，汇总后算 ECE/MCE/Brier。
    返回各方法在留出预测上的指标（诚实评估）。
    """
    rng = np.random.default_rng(seed)
    idx = rng.permutation(len(w))
    folds = np.array_split(idx, n_folds)

    oof_iso = np.zeros(len(w))
    oof_platt = np.zeros(len(w))

    for k in range(n_folds):
        test_idx = folds[k]
        train_idx = np.concatenate([folds[j] for j in range(n_folds) if j != k])
        wt, yt = w[train_idx], y[train_idx]

        iso = _fit_isotonic(wt, yt)
        oof_iso[test_idx] = iso.predict(w[test_idx])

        platt = _fit_platt(wt, yt)
        oof_platt[test_idx] = platt.predict_proba(w[test_idx].reshape(-1, 1))[:, 1]

    return {
        "raw":      _metrics(w, y, n_bins),
        "isotonic": _metrics(oof_iso, y, n_bins),
        "platt":    _metrics(oof_platt, y, n_bins),
    }


# ── 主流程 ────────────────────────────────────────────────────────────────────

def fit_and_select(
    df: pd.DataFrame,
    target_col: str = "macro_concordant",
    weight_col: str = "top_candidate_weight",
    n_folds: int = 5,
    n_bins: int = 10,
) -> tuple[dict, dict]:
    """
    拟合两种校准器，CV 选 ECE 更低者作生产校准器，全量重新拟合。
    返回 (calibrator_dict, cv_metrics)。
    """
    valid = df[[weight_col, target_col]].dropna()
    w = valid[weight_col].to_numpy(dtype=float)
    y = valid[target_col].to_numpy(dtype=float)
    logger.info(f"校准拟合样本：{len(w)}（target={target_col}）")

    cv = cross_validate(w, y, n_folds=n_folds, n_bins=n_bins)
    for name, m in cv.items():
        logger.info(
            f"  CV[{name:8s}] ECE={m['ece']:.4f} MCE={m['mce']:.4f} Brier={m['brier']:.4f}"
        )

    # 选 CV ECE 更低者（raw 不参与选择，仅作基线）
    best = "isotonic" if cv["isotonic"]["ece"] <= cv["platt"]["ece"] else "platt"
    logger.info(f"  → 选用 {best}（CV ECE 更低）")

    # 全量重新拟合
    iso = _fit_isotonic(w, y)
    platt = _fit_platt(w, y)

    calibrator = {
        "method":        best,
        "target":        target_col,
        "weight_source": weight_col,
        "fit_n_samples": int(len(w)),
        "cv_metrics":    cv,
        "isotonic":      _isotonic_to_dict(iso),
        "platt":         _platt_to_dict(platt),
    }
    return calibrator, cv


def main(argv=None):
    parser = argparse.ArgumentParser(description="C3 后验校准器拟合")
    parser.add_argument(
        "--concordance", required=True,
        help="haplogroup_concordance.py 的逐样本 TSV（含 top_candidate_weight + target）",
    )
    parser.add_argument(
        "--calibrator", required=True,
        help="校准器 JSON 输出路径（生产侧 resolve_placement 加载）",
    )
    parser.add_argument(
        "--report-tsv", default=None,
        help="校准前后指标对比 TSV（可选）",
    )
    parser.add_argument(
        "--target-col", default="macro_concordant",
        help="校准目标列（默认 macro_concordant）",
    )
    parser.add_argument("--n-folds", type=int, default=5, help="CV 折数（默认 5）")
    parser.add_argument("--n-bins", type=int, default=10, help="ECE 分桶（默认 10）")
    args = parser.parse_args(argv)

    df = pd.read_csv(args.concordance, sep="\t")
    logger.info(f"读取逐样本数据：{len(df)} 行")

    calibrator, cv = fit_and_select(
        df,
        target_col=args.target_col,
        n_folds=args.n_folds,
        n_bins=args.n_bins,
    )

    cal_path = Path(args.calibrator)
    cal_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cal_path, "w", encoding="utf-8") as fh:
        json.dump(calibrator, fh, ensure_ascii=False, indent=2)
    logger.info(f"校准器已写出：{cal_path}（method={calibrator['method']}）")

    if args.report_tsv:
        rows = []
        for name in ["raw", "isotonic", "platt"]:
            m = cv[name]
            rows.append({
                "method":   name,
                "selected": (name == calibrator["method"]),
                "cv_ece":   m["ece"],
                "cv_mce":   m["mce"],
                "cv_brier": m["brier"],
            })
        rep = pd.DataFrame(rows)
        rep_path = Path(args.report_tsv)
        rep_path.parent.mkdir(parents=True, exist_ok=True)
        rep.to_csv(rep_path, sep="\t", index=False, float_format="%.4f")
        logger.info(f"指标对比已写出：{rep_path}")
        print(rep.to_string(index=False))

    return 0


if __name__ == "__main__":
    sys.exit(main())
