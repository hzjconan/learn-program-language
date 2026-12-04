"""A10 主练习：线程、进程与阻塞任务边界。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal
import math

@dataclass(frozen=True)
class JobTiming:
    """一个阻塞IO任务的线程内开始/结束时间，使用time.monotonic()。"""

    job_id: int
    start: float
    end: float


def blocking_io_job(job_id: int, delay: float) -> JobTiming:
    """用time.sleep模拟同步阻塞IO，并记录墙钟区间。"""
    start = time.monotonic()
    time.sleep(delay)
    end = time.monotonic()
    return JobTiming(job_id=job_id, start=start, end=end)


async def run_blocking_io_jobs(
    delays: Sequence[float],
    max_concurrency: int,
) -> list[JobTiming]:
    """在线程中运行同步阻塞IO任务，但不阻塞事件循环。

    参数要求：
    - delays中的每项都是有限数值且 >= 0；bool不是合法数值。
    - max_concurrency是 >= 1 的int；bool不合法。
    - 非法参数在任何阻塞任务启动前抛ValueError。

    行为要求：
    - 每个delay对应一个job_id，job_id为输入下标。
    - 所有blocking_io_job都通过asyncio.to_thread运行，不能直接同步调用。
    - 同时在运行的阻塞任务不超过max_concurrency。
    - 返回顺序保持输入顺序，不按完成顺序重排。
    - 空输入返回[]；空输入也要先验证max_concurrency。
    - 调用方取消必须继续传播，不能吞掉CancelledError。
    """
    # TODO：先校验参数，再组合asyncio.Semaphore、asyncio.to_thread和gather。
    if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
        raise ValueError("max_concurrency must be >= 1")
    for delay in delays:
        if isinstance(delay, bool) or not isinstance(delay, (int, float)):
            raise ValueError("delays must be finite numbers >= 0")
        if isinstance(delay, float) and not math.isfinite(delay):
            raise ValueError("delays must be finite numbers >= 0")
        if delay < 0:
            raise ValueError("delays must be finite numbers >= 0")

    semaphore = asyncio.Semaphore(max_concurrency)
    async def run_one(job_id: int, delay: float) -> JobTiming:
        async with semaphore:
            return await asyncio.to_thread(blocking_io_job, job_id, delay)
    return await asyncio.gather(*(run_one(job_id, delay) for job_id, delay in enumerate(delays)))


def cpu_job(n: int) -> int:
    """确定性的纯Python CPU工作负载，供线程/进程对比。"""
    total = 0
    for i in range(n):
        total = (total + (i * i) % 97) % 1_000_003
    return total


GLOBAL_COUNTER = 0


def increment_global(amount: int) -> int:
    """增加模块级计数器，用于观察线程共享内存与进程内存隔离。"""
    global GLOBAL_COUNTER
    GLOBAL_COUNTER += amount
    return GLOBAL_COUNTER


CpuMode = Literal["sequential", "thread", "process"]


def run_cpu_jobs(
    values: Sequence[int],
    mode: CpuMode,
    *,
    max_workers: int | None = None,
    worker: Callable[[int], int] = cpu_job,
) -> list[int]:
    """按指定模式运行纯Python CPU任务。

    参数要求：
    - values中的每项都是 >= 0 的int；bool不合法。
    - mode必须是"sequential"、"thread"或"process"。
    - max_workers为None或 >= 1 的int；bool不合法。
    - worker必须可调用。
    - 非法参数在任何任务启动前抛ValueError。

    行为要求：
    - "sequential"在当前线程逐个执行，不创建executor。
    - "thread"使用ThreadPoolExecutor。
    - "process"使用ProcessPoolExecutor，让纯Python任务有机会利用多核。
    - executor必须用上下文管理器或等价finally可靠关闭。
    - 返回顺序保持输入顺序。
    - 空输入返回[]；空输入也要先验证mode/max_workers/worker。
    """
    # TODO：先校验参数，再按模式选择顺序执行、线程池或进程池。
    if mode not in ("sequential", "thread", "process"):
        raise ValueError('mode must be "sequential", "thread" or "process"')
    if max_workers is not None and (
        isinstance(max_workers, bool)
        or not isinstance(max_workers, int)
        or max_workers < 1
    ):
        raise ValueError("max_workers must be None or an int >= 1")
    if not callable(worker):
        raise ValueError("worker must be callable")
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("values must be ints >= 0")

    # TODO：按mode执行任务，并保持返回顺序。
    if mode == "sequential":
        return [worker(value) for value in values]
    elif mode == "thread":
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            return list(executor.map(worker, values))
    elif mode == "process":
        with ProcessPoolExecutor(max_workers=max_workers) as executor:
            return list(executor.map(worker, values))
