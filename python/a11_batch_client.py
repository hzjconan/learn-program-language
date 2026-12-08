from dataclasses import dataclass
from typing import Literal
import asyncio
import math
from collections.abc import Awaitable, Callable


@dataclass
class BatchRequest:
    request_id: str
    prompt: str

@dataclass
class BatchResult:
    request_id: str
    status: Literal["success", "error", "timeout"]
    output: str | None = None
    error: str | None = None
    attempts: int = 0

class ModelCallError(Exception):
    pass

class RetryableModelError(ModelCallError):
    pass

async def run_one(request: BatchRequest,
    call_model: Callable[[BatchRequest], Awaitable[str]],
    *,
    semaphore: asyncio.Semaphore,
    total_timeout: float = 5.0,
    max_attempts: int = 1,
    retry_delay: float = 0.05
) -> BatchResult:
    """Run a single request."""
    if (
        isinstance(total_timeout, bool)
        or not isinstance(total_timeout, (int, float))
        or not math.isfinite(total_timeout)
        or total_timeout <= 0
    ):
        raise ValueError(f"total_timeout must be a positive finite number, got {total_timeout!r}")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
        raise ValueError(f"max_attempts must be a positive integer, got {max_attempts!r}")
    if (
        isinstance(retry_delay, bool)
        or not isinstance(retry_delay, (int, float))
        or not math.isfinite(retry_delay)
        or retry_delay < 0
    ):
        raise ValueError(f"retry_delay must be a non-negative finite number, got {retry_delay!r}")

    attempts = 0
    last_error: str | None = None
    try:
        # 总期限只创建一次，覆盖等待 semaphore、调用、退避的整个过程
        async with asyncio.timeout(total_timeout) as timeout_scope:
            while attempts < max_attempts:
                # 每次调用都重新获取额度，调用结束（成功或失败）立即释放
                async with semaphore:
                    attempts += 1
                    try:
                        output = await call_model(request)
                        return BatchResult(request_id=request.request_id, status="success", output=output, attempts=attempts)
                    except RetryableModelError as e:
                        last_error = str(e)
                    except ModelCallError as e:
                        # 不可重试错误：立即返回失败
                        return BatchResult(request_id=request.request_id, status="error", error=str(e), attempts=attempts)
                # 已释放额度再退避；最后一次失败后无需再等
                if attempts < max_attempts:
                    await asyncio.sleep(retry_delay)
    except asyncio.TimeoutError:
        if not timeout_scope.expired():
            raise
        return BatchResult(request_id=request.request_id, status="timeout", error="total timeout exceeded", attempts=attempts)

    # 重试耗尽，保留最后一次错误说明
    return BatchResult(request_id=request.request_id, status="error", error=last_error, attempts=attempts)

async def run_batch(
    requests: list[BatchRequest],
    call_model: Callable[[BatchRequest], Awaitable[str]],
    *,
    max_concurrency: int = 3,
    total_timeout: float = 5.0,
    max_attempts: int = 1,
    retry_delay: float = 0.05,
) -> list[BatchResult]:
    """Run a batch of requests, returning results in input order."""
    # 配置校验必须在创建任务之前完成，空输入也要校验
    if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
        raise ValueError(f"max_concurrency must be a positive integer, got {max_concurrency!r}")
    if (
        isinstance(total_timeout, bool)
        or not isinstance(total_timeout, (int, float))
        or not math.isfinite(total_timeout)
        or total_timeout <= 0
    ):
        raise ValueError(f"total_timeout must be a positive finite number, got {total_timeout!r}")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
        raise ValueError(f"max_attempts must be a positive integer, got {max_attempts!r}")
    if (
        isinstance(retry_delay, bool)
        or not isinstance(retry_delay, (int, float))
        or not math.isfinite(retry_delay)
        or retry_delay < 0
    ):
        raise ValueError(f"retry_delay must be a non-negative finite number, got {retry_delay!r}")

    semaphore = asyncio.Semaphore(max_concurrency)
    tasks = [
        asyncio.create_task(
            run_one(
                request,
                call_model,
                semaphore=semaphore,
                total_timeout=total_timeout,
                max_attempts=max_attempts,
                retry_delay=retry_delay,
            )
        )
        for request in requests
    ]
    try:
        # 不用 return_exceptions=True：意外异常和整批取消继续向上传播
        return await asyncio.gather(*tasks)
    finally:
        # 只取消尚未收到取消请求的任务；已在取消中的任务继续等待其清理收尾
        for task in tasks:
            if not task.done() and task.cancelling() == 0:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
