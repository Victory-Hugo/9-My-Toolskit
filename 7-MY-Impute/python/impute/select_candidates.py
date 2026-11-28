"""
impute/select_candidates.py
自适应 top-N 候选节点选择。

策略（手册第二节 / 计划 2.2）：
  L* = max(scores)
  候选集 = { node : L* - scores[node] < Δ }
  按分数降序截断到 N_max
  候选权重 = softmax(scores[candidates])
"""

import sys
import argparse
import logging

import numpy as np

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def softmax(x: np.ndarray) -> np.ndarray:
    """数值稳定的 softmax"""
    x_shifted = x - x.max()
    exp_x = np.exp(x_shifted)
    return exp_x / exp_x.sum()


def select_candidates(
    scores: np.ndarray,
    delta: float = 4.605,
    n_max: int = 10,
) -> tuple[np.ndarray, np.ndarray]:
    """
    选出候选节点及其权重。

    参数
    ----
    scores : (n_nodes,) float64，log-likelihood 得分
    delta  : 似然比阈值，默认 log(100) ≈ 4.605
    n_max  : 候选节点上限

    返回
    ----
    candidate_indices : (k,) int，候选节点的行索引（按分数降序排列）
    candidate_weights : (k,) float64，softmax 权重
    """
    if len(scores) == 0:
        return np.array([], dtype=np.int64), np.array([], dtype=np.float64)

    best_score = scores.max()
    # 似然比过滤：L* - score < Δ  →  score > L* - Δ
    threshold = best_score - delta
    in_window = np.where(scores > threshold)[0]

    if len(in_window) == 0:
        # 兜底：至少保留最高分节点
        in_window = np.array([np.argmax(scores)], dtype=np.int64)

    # 按分数降序排序，截断到 N_max
    sorted_idx = in_window[np.argsort(scores[in_window])[::-1]]
    candidate_indices = sorted_idx[:n_max]

    # softmax 权重
    candidate_weights = softmax(scores[candidate_indices])

    logger.debug(
        f"候选节点数：{len(candidate_indices)}（Δ窗口内 {len(in_window)} 个，"
        f"最高分 {best_score:.2f}，阈值 {threshold:.2f}）"
    )
    return candidate_indices, candidate_weights


def main(argv=None):
    """命令行调试接口"""
    parser = argparse.ArgumentParser(description="测试候选节点选择")
    parser.add_argument("--delta", type=float, default=4.605)
    parser.add_argument("--n-max", type=int, default=10)
    args = parser.parse_args(argv)

    # 简单演示：5 个节点，人工分数
    scores = np.array([-10.0, -5.0, -4.0, -4.1, -20.0])
    indices, weights = select_candidates(scores, args.delta, args.n_max)
    print("候选节点索引:", indices)
    print("候选权重:", weights)
    return 0


if __name__ == "__main__":
    sys.exit(main())
