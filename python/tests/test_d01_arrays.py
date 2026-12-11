"""D01 测试：用 NumPy 汇总二维成绩。"""

import copy

import numpy as np
import pytest

from d01_arrays import summarize_scores


def test_summarize_scores_normal_path():
    rows = [[80, 90, 70], [60, 75, 85]]
    snapshot = copy.deepcopy(rows)  # 调用前的独立快照

    result = summarize_scores(rows)

    # 期望值全部手算，不借助 NumPy：
    # 课程均值：第 1 科 (80+60)/2 = 70
    #           第 2 科 (90+75)/2 = 82.5
    #           第 3 科 (70+85)/2 = 77.5
    # 学生均值：学生 A (80+90+70)/3 = 80
    #           学生 B (60+75+85)/3 = 220/3
    # 学生最高分：学生 A 90，学生 B 85
    # 总均值：全部 6 个分数之和 460，460/6 = 76.666...
    np.testing.assert_allclose(result["course_means"], [70.0, 82.5, 77.5], rtol=1e-6)
    np.testing.assert_allclose(result["student_means"], [80.0, 220 / 3], rtol=1e-6)
    np.testing.assert_allclose(result["student_max"], [90.0, 85.0], rtol=1e-6)
    assert result["overall_mean"] == pytest.approx(460 / 6)

    # 三个数组的类型、shape、dtype
    for key, shape in {
        "course_means": (3,),
        "student_means": (2,),
        "student_max": (2,),
    }.items():
        assert isinstance(result[key], np.ndarray), key
        assert result[key].shape == shape, key
        assert result[key].dtype == np.float32, key

    # 标量总均值必须是 Python 内置 float
    assert type(result["overall_mean"]) is float

    # 原输入未被修改
    assert rows == snapshot


@pytest.mark.parametrize(
    (
        "rows",
        "expected_course_means",
        "expected_student_means",
        "expected_student_max",
        "expected_overall_mean",
    ),
    [
        pytest.param(
            [[10, 20, 30]],
            [10.0, 20.0, 30.0],
            [20.0],
            [30.0],
            20.0,
            id="one-student-many-courses",
        ),
        pytest.param(
            [[10], [20], [30]],
            [20.0],
            [10.0, 20.0, 30.0],
            [10.0, 20.0, 30.0],
            20.0,
            id="many-students-one-course",
        ),
        pytest.param(
            [[7]],
            [7.0],
            [7.0],
            [7.0],
            7.0,
            id="single-cell",
        ),
    ],
)
def test_summarize_scores_boundary_shapes(
    rows,
    expected_course_means,
    expected_student_means,
    expected_student_max,
    expected_overall_mean,
):
    snapshot = copy.deepcopy(rows)

    result = summarize_scores(rows)

    # 期望值手算：
    # [[10, 20, 30]]：1 名学生，课程均值即各科分数，学生均值 (10+20+30)/3 = 20
    # [[10], [20], [30]]：3 名学生各 1 科，课程均值 (10+20+30)/3 = 20
    # [[7]]：单人单课，四项统计都退化为 7
    np.testing.assert_allclose(result["course_means"], expected_course_means, rtol=1e-6)
    np.testing.assert_allclose(result["student_means"], expected_student_means, rtol=1e-6)
    np.testing.assert_allclose(result["student_max"], expected_student_max, rtol=1e-6)
    assert result["overall_mean"] == pytest.approx(expected_overall_mean)

    # 关键：聚合后剩余的轴即使长度为 1 也要保留，不能塌缩成标量 ()
    for key, expected in {
        "course_means": expected_course_means,
        "student_means": expected_student_means,
        "student_max": expected_student_max,
    }.items():
        assert isinstance(result[key], np.ndarray), key
        assert result[key].shape == np.shape(expected), key
        assert result[key].ndim == 1, key
        assert result[key].dtype == np.float32, key

    assert type(result["overall_mean"]) is float

    assert rows == snapshot


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param([], id="empty-input"),
        pytest.param([[]], id="two-dim-without-elements"),
        pytest.param([1, 2, 3], id="one-dim"),
        pytest.param([[[1, 2], [3, 4]]], id="three-dim"),
        pytest.param([[1, 2], [3]], id="ragged-rows"),
    ],
)
def test_summarize_scores_invalid_shapes(rows):
    snapshot = copy.deepcopy(rows)

    with pytest.raises(ValueError):
        summarize_scores(rows)

    # 异常块外确认：失败路径也没有修改原输入
    assert rows == snapshot
