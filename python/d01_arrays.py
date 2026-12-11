import numpy as np

def summarize_scores(
    rows: list[list[float]],
) -> dict[str, np.ndarray | float]:
    scores = np.array(rows, dtype=np.float32)
    if scores.ndim != 2:
        raise ValueError("输入必须是二维数组")
    if scores.size == 0:
        raise ValueError("输入数组不能为空")
    return {
        'course_means': np.mean(scores, axis=0),
        'student_means': np.mean(scores, axis=1),
        'student_max': np.max(scores, axis=1),
        'overall_mean': float(np.mean(scores)),
    }