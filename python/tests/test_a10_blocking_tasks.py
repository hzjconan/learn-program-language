"""A10 测试骨架：线程、进程与阻塞任务边界。"""

import asyncio
import threading
import time

import pytest

import a10_blocking_tasks as tasks
from a10_blocking_tasks import JobTiming, run_blocking_io_jobs, run_cpu_jobs


# 第一阶段：用户补run_blocking_io_jobs测试。
# 至少覆盖：
# - 返回结果保持输入顺序
# - max_concurrency=1时任务区间不重叠
# - max_concurrency=2时允许重叠，但不能超过并发上限
# - 非法delay/max_concurrency在任何任务启动前抛ValueError
# - 外部取消传播CancelledError
#
# 第二阶段：用户补run_cpu_jobs测试。
# 至少覆盖：
# - sequential/thread/process三种模式结果一致且保持输入顺序
# - 空输入
# - 非法value/mode/max_workers/worker
# - 用increment_global观察：thread模式影响父进程模块全局变量，process模式不影响
#
# 注意：process模式在macOS默认spawn；worker必须是模块顶层可导入函数。
# 运行测试推荐使用：.venv/bin/python -m pytest tests/test_a10_blocking_tasks.py -q


def _max_overlap(timings: list[JobTiming]) -> int:
    """用开始/结束事件统计同一时刻最多有多少任务区间生效。"""
    events = sorted(
        [(t.start, 1) for t in timings] + [(t.end, -1) for t in timings],
        key=lambda event: (event[0], event[1]),
    )
    current = peak = 0
    for _, delta in events:
        current += delta
        peak = max(peak, current)
    return peak


def test_run_blocking_io_jobs_results_keep_input_order():
    timings = asyncio.run(run_blocking_io_jobs([0.1, 0.01, 0.05], 3))

    assert [t.job_id for t in timings] == [0, 1, 2]
    assert all(isinstance(t, JobTiming) for t in timings)
    # 完成顺序与输入顺序不同，证明结果不是按完成顺序重排
    assert [t.job_id for t in sorted(timings, key=lambda t: t.end)] == [1, 2, 0]


def test_run_blocking_io_jobs_max_concurrency_one_has_no_overlap():
    timings = asyncio.run(run_blocking_io_jobs([0.05, 0.05, 0.05], 1))

    assert _max_overlap(timings) == 1
    ordered = sorted(timings, key=lambda t: t.job_id)
    for previous, current in zip(ordered, ordered[1:]):
        assert current.start >= previous.end - 1e-6


def test_run_blocking_io_jobs_max_concurrency_two_allows_overlap_but_caps():
    started = time.monotonic()
    timings = asyncio.run(run_blocking_io_jobs([0.08, 0.08, 0.08, 0.08], 2))
    elapsed = time.monotonic() - started

    assert _max_overlap(timings) == 2
    # 完全不限制并发时约 0.08s，完全串行时约 0.32s，两路并发应接近 0.16s
    assert 0.12 <= elapsed < 0.30


def test_run_blocking_io_jobs_empty_input_returns_empty_list():
    assert asyncio.run(run_blocking_io_jobs([], 2)) == []


def test_run_blocking_io_jobs_empty_input_still_validates_max_concurrency():
    with pytest.raises(ValueError):
        asyncio.run(run_blocking_io_jobs([], 0))


@pytest.mark.parametrize("max_concurrency", [0, -1, True, 1.5, "2", None])
def test_run_blocking_io_jobs_invalid_max_concurrency_raises_before_start(max_concurrency, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(
        tasks, "blocking_io_job", lambda job_id, delay: calls.append(job_id)
    )

    with pytest.raises(ValueError):
        asyncio.run(run_blocking_io_jobs([0.01], max_concurrency))

    assert calls == []


@pytest.mark.parametrize(
    "delays",
    [
        [-0.1],
        [float("nan")],
        [float("inf")],
        [True],
        [False],
        ["0.1"],
        [None],
    ],
)
def test_run_blocking_io_jobs_invalid_delays_raise_before_start(delays, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(
        tasks, "blocking_io_job", lambda job_id, delay: calls.append(job_id)
    )

    with pytest.raises(ValueError):
        asyncio.run(run_blocking_io_jobs(delays, 2))

    assert calls == []


def test_run_blocking_io_jobs_external_cancellation_propagates():
    async def scenario():
        task = asyncio.create_task(run_blocking_io_jobs([0.3, 0.3], 2))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


CPU_MODES = ("sequential", "thread", "process")


def test_run_cpu_jobs_modes_agree_and_keep_input_order():
    values = [5, 2, 9, 0]
    expected = [tasks.cpu_job(value) for value in values]

    for mode in CPU_MODES:
        assert run_cpu_jobs(values, mode, max_workers=2) == expected


@pytest.mark.parametrize("mode", CPU_MODES)
def test_run_cpu_jobs_empty_input_returns_empty_list(mode):
    assert run_cpu_jobs([], mode) == []


@pytest.mark.parametrize(
    ("mode", "kwargs"),
    [
        ("parallel", {}),
        ("thread", {"max_workers": 0}),
        ("sequential", {"worker": None}),
    ],
)
def test_run_cpu_jobs_empty_input_still_validates(mode, kwargs):
    with pytest.raises(ValueError):
        run_cpu_jobs([], mode, **kwargs)


@pytest.mark.parametrize("mode", ["parallel", "", "SEQUENTIAL", None, 1])
def test_run_cpu_jobs_invalid_mode_raises(mode):
    with pytest.raises(ValueError):
        run_cpu_jobs([1], mode)


@pytest.mark.parametrize("max_workers", [0, -1, True, False, 1.5, "2"])
def test_run_cpu_jobs_invalid_max_workers_raises(max_workers):
    with pytest.raises(ValueError):
        run_cpu_jobs([1], "thread", max_workers=max_workers)


@pytest.mark.parametrize("worker", [None, 123, "cpu_job", []])
def test_run_cpu_jobs_invalid_worker_raises(worker):
    with pytest.raises(ValueError):
        run_cpu_jobs([1], "sequential", worker=worker)


@pytest.mark.parametrize("values", [[-1], [True], [False], [1.0], [None], ["1"]])
@pytest.mark.parametrize("mode", CPU_MODES)
def test_run_cpu_jobs_invalid_values_raise_before_start(values, mode):
    calls: list[int] = []

    def record(value: int) -> int:
        calls.append(value)
        return value

    with pytest.raises(ValueError):
        run_cpu_jobs(values, mode, worker=record)

    assert calls == []


def test_run_cpu_jobs_sequential_updates_parent_global(monkeypatch):
    monkeypatch.setattr(tasks, "GLOBAL_COUNTER", 0)

    results = run_cpu_jobs([1, 1, 1], "sequential", worker=tasks.increment_global)

    assert len(results) == 3
    assert tasks.GLOBAL_COUNTER == 3


def test_run_cpu_jobs_thread_updates_parent_global(monkeypatch):
    monkeypatch.setattr(tasks, "GLOBAL_COUNTER", 0)

    run_cpu_jobs([1, 1, 1], "thread", max_workers=2, worker=tasks.increment_global)

    # 线程共享父进程模块状态；但 += 存在竞态，不能断言精确总和
    assert tasks.GLOBAL_COUNTER > 0


def test_run_cpu_jobs_thread_workers_overlap():
    lock = threading.Lock()
    active = 0
    max_active = 0

    def tracking_worker(value: int) -> int:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return value

    run_cpu_jobs([0, 0, 0, 0], "thread", max_workers=2, worker=tracking_worker)

    # 若 thread 分支退化成顺序执行，最大活跃数只会是 1
    assert max_active > 1


def test_run_cpu_jobs_process_does_not_update_parent_global(monkeypatch):
    monkeypatch.setattr(tasks, "GLOBAL_COUNTER", 0)

    results = run_cpu_jobs(
        [1, 1, 1], "process", max_workers=2, worker=tasks.increment_global
    )

    assert len(results) == 3
    assert tasks.GLOBAL_COUNTER == 0
