"""A09 主练习：可限速、可重试的异步模型调用边界。"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class RetryPolicy:
    """max_attempts 表示总共尝试次数，包含第一次。"""

    max_attempts: int = 3
    base_delay: float = 0.05
    max_delay: float = 0.5


_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """返回合法的非负数值 Retry-After，无法解析时返回 None。"""
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


class MinIntervalRateLimiter:
    """按最小开始间隔限制异步操作的开始节奏。"""

    def __init__(self, min_interval: float) -> None:
        """min_interval 为有限数值且 >= 0；非法值抛 ValueError。"""
        # TODO：保存配置，并准备跨并发任务共享的限速状态。
        if min_interval is None or not isinstance(min_interval, (int, float)) or not math.isfinite(min_interval) or min_interval < 0:
            raise ValueError("min_interval must be a finite number >= 0")
        self.min_interval = min_interval
        self.lock = asyncio.Lock()
        self.last_start_time: float | None = None

    async def wait(self) -> None:
        """等待直到当前调用可以开始。

        并发调用者按开始顺序至少间隔 min_interval 秒。
        等待期间收到取消时，取消必须继续传播。
        """
        # TODO：用 asyncio.Lock 与 time.monotonic() 安排开始时间。
        async with self.lock:
            current_time = time.monotonic()
            if self.last_start_time is not None:
                gap = current_time - self.last_start_time
                if gap < self.min_interval:
                    await asyncio.sleep(self.min_interval - gap)
            self.last_start_time = time.monotonic()


async def post_json_with_retry(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
    *,
    idempotency_key: str,
    retry_policy: RetryPolicy,
    total_timeout: float,
    rate_limiter: MinIntervalRateLimiter | None = None,
) -> dict[str, Any]:
    """向模型边界POST JSON，并按明确策略重试。

    参数要求：
    - idempotency_key 是非空字符串；本练习假定服务端按该键去重。
    - retry_policy.max_attempts 是 >= 1 的整数，包含第一次尝试。
    - base_delay/max_delay 是有限数值，>= 0 且 base_delay <= max_delay。
    - total_timeout 是有限数值且 > 0。
    - 非法参数在任何网络请求前抛 ValueError。

    行为要求：
    - 不关闭传入的client；client由调用方拥有。
    - 每次真正发POST前都经过rate_limiter（如果提供），重试也算新的请求。
    - 请求头包含 Idempotency-Key。
    - total_timeout覆盖整个函数，包括限速等待、网络请求和退避等待。
    - 2xx响应调用raise_for_status后返回response.json()。
    - httpx.TransportError，以及状态码429/500/502/503/504，在次数允许时重试。
    - 其他HTTP状态码不重试，保留原始HTTPStatusError传播。
    - 达到最大尝试次数后传播最后一次错误。
    - 普通退避为base_delay * 2 ** (已失败次数 - 1)，封顶max_delay。
    - 若响应带合法的非负数值Retry-After，本次等待至少取退避值与Retry-After的较大者。
    - 调用方取消必须继续传播，不能转换成重试或普通异常。
    """
    # TODO：先校验参数，再组合限速、HTTP调用、重试分类、退避和总期限。
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise ValueError("idempotency_key must be a non-empty string")
    if (
        not isinstance(total_timeout, (int, float))
        or not math.isfinite(total_timeout)
        or total_timeout <= 0
    ):
        raise ValueError("total_timeout must be a finite number > 0")
    if (
        not isinstance(retry_policy.base_delay, (int, float))
        or not math.isfinite(retry_policy.base_delay)
        or retry_policy.base_delay < 0
    ):
        raise ValueError("base_delay must be a finite number >= 0")
    if (
        not isinstance(retry_policy.max_delay, (int, float))
        or not math.isfinite(retry_policy.max_delay)
        or retry_policy.max_delay < 0
    ):
        raise ValueError("max_delay must be a finite number >= 0")
    if retry_policy.max_delay < retry_policy.base_delay:
        raise ValueError("max_delay must be >= base_delay")
    if not isinstance(retry_policy.max_attempts, int) or retry_policy.max_attempts < 1:
        raise ValueError("max_attempts must be an integer >= 1")

    headers = {"Idempotency-Key": idempotency_key}

    async with asyncio.timeout(total_timeout):
        for attempt in range(1, retry_policy.max_attempts + 1):
            if rate_limiter is not None:
                await rate_limiter.wait()

            try:
                response = await client.post(url, json=payload, headers=headers)
            except httpx.TransportError:
                if attempt >= retry_policy.max_attempts:
                    raise
                backoff = min(
                    retry_policy.base_delay * 2 ** (attempt - 1),
                    retry_policy.max_delay,
                )
                await asyncio.sleep(backoff)
                continue

            if response.status_code in _RETRYABLE_STATUS_CODES:
                if attempt >= retry_policy.max_attempts:
                    response.raise_for_status()
                delay = min(
                    retry_policy.base_delay * 2 ** (attempt - 1),
                    retry_policy.max_delay,
                )
                retry_after = _retry_after_seconds(response)
                if retry_after is not None:
                    delay = max(delay, retry_after)
                await asyncio.sleep(delay)
                continue

            response.raise_for_status()
            return response.json()

