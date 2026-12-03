"""A09 测试骨架：使用 httpx.MockTransport，不访问真实网络。"""

import asyncio
import time

import httpx
import pytest

from a09_model_client import MinIntervalRateLimiter, RetryPolicy, post_json_with_retry


def make_client(handler) -> httpx.AsyncClient:
    transport = httpx.MockTransport(handler)
    return httpx.AsyncClient(transport=transport, base_url="http://model.test")


# 第一阶段：用户补 MinIntervalRateLimiter 测试。
# 至少覆盖：并发wait的开始时间间隔、min_interval=0、非法参数、等待中取消。
@pytest.mark.parametrize("value", [
    -0.1,
    None,
    "0.1",
    float("nan"),
    float("inf"),
    float("-inf"),
])
def test_min_interval_rate_limiter_invalid_args(value):
    with pytest.raises(ValueError):
        MinIntervalRateLimiter(value)


def test_min_interval_rate_limiter_zero_interval():
    rate_limiter = MinIntervalRateLimiter(0)

    async def scenario():
        start = time.monotonic()
        await rate_limiter.wait()
        await rate_limiter.wait()
        await rate_limiter.wait()
        return time.monotonic() - start

    elapsed = asyncio.run(scenario())
    assert elapsed < 0.05, elapsed

def test_min_interval_rate_limiter():
    interval = 0.2
    rate_limiter = MinIntervalRateLimiter(interval)
    starts: list[float] = []

    async def worker(s: str):
        await rate_limiter.wait()
        starts.append(time.monotonic())
        return s.lower()

    async def concurrent_run():
        await asyncio.gather(worker("A"), worker("B"), worker("C"))

    asyncio.run(concurrent_run())

    assert len(starts) == 3
    gaps = [later - earlier for earlier, later in zip(starts, starts[1:])]
    assert all(gap >= interval * 0.9 for gap in gaps), gaps


def test_rate_limiter_cancelled_while_waiting():
    rate_limiter = MinIntervalRateLimiter(1.0)

    async def scenario():
        await rate_limiter.wait()  # 第一次立即通过，并记下开始时间

        waiting = asyncio.create_task(rate_limiter.wait())
        await asyncio.sleep(0)  # 让 waiting 推进到限速等待中
        assert not waiting.done()

        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert waiting.cancelled() is True

    asyncio.run(scenario())

# 第二阶段：用户补 post_json_with_retry 测试。
# 至少覆盖：成功、可重试状态后成功、不可重试状态、传输错误、最大次数、
# Retry-After、幂等键请求头、限速是否覆盖重试、total_timeout、调用方取消、非法参数。
def test_post_json_with_retry_success():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"content": "hello"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-1",
                retry_policy=RetryPolicy(),
                total_timeout=1,
            )

    result = asyncio.run(scenario())

    assert result == {"content": "hello"}
    assert len(calls) == 1
    assert calls[0].headers["Idempotency-Key"] == "req-1"


def test_post_json_with_retry_retryable_then_success():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={"content": "ok"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-2",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=1,
            )

    result = asyncio.run(scenario())

    assert result == {"content": "ok"}
    assert len(calls) == 2

def test_post_json_with_retry_unretryable():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(400, json={"error": "invalid parameters"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-2",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=1,
            )

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(scenario())
    assert len(calls) == 1

def test_post_json_with_retry_success_after_transport_error():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
           raise httpx.ConnectError("connect failed", request=request)
        return httpx.Response(200, json={"content": "ok"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-2",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=1,
            )

    result = asyncio.run(scenario())

    assert result == {"content": "ok"}
    assert len(calls) == 2

def test_post_json_with_retry_failed_after_max_retry_reached():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503, json={"content": "unknown error"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-2",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=1,
            )

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(scenario())
    assert len(calls) == 2

def test_post_json_with_retry_retry_after():
    calls: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(time.monotonic())
        if len(calls) == 1:
           return httpx.Response(429, headers={"Retry-After": "0.05"})
        return httpx.Response(200, json={"content": "ok"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-2",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=1,
            )


    result = asyncio.run(scenario())
    assert result == {"content": "ok"}
    assert len(calls) == 2
    assert calls[1] - calls[0] >= 0.05

def test_post_json_with_retry_interval_with_rate_limiter():
    calls: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(time.monotonic())
        if len(calls) == 1:
           return httpx.Response(503)
        return httpx.Response(200, json={"content": "ok"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-2",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=1,
                rate_limiter=MinIntervalRateLimiter(min_interval=0.05),
            )
    result = asyncio.run(scenario())
    assert result == {"content": "ok"}
    assert len(calls) == 2
    assert calls[1] - calls[0] >= 0.05

def test_post_json_with_retry_total_timeout_reached():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
           return httpx.Response(429, headers={"Retry-After": "0.2"})
        return httpx.Response(200, json={"content": "ok"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-2",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=0.02,
            )
    with pytest.raises(TimeoutError):
        asyncio.run(scenario())
    assert len(calls) == 1

def test_post_json_with_retry_cancel_not_trigger_retry():
    calls: list[httpx.Request] = []
    started = asyncio.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        started.set()
        return httpx.Response(503, headers={"Retry-After": "1"})

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-2",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=2,
            )

    async def run():
        task = asyncio.create_task(scenario())
        await started.wait()
        await asyncio.sleep(0)  # 让第一次请求结束并进入退避等待
        assert not task.done()

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled() is True
        assert len(calls) == 1  # 取消没有触发第二次请求

    asyncio.run(run())


@pytest.mark.parametrize("overrides", [
    pytest.param({"idempotency_key": ""}, id="empty-key"),
    pytest.param({"idempotency_key": "   "}, id="blank-key"),
    pytest.param({"idempotency_key": None}, id="none-key"),
    pytest.param({"idempotency_key": 123}, id="int-key"),
    pytest.param({"total_timeout": 0}, id="zero-timeout"),
    pytest.param({"total_timeout": -1}, id="negative-timeout"),
    pytest.param({"total_timeout": None}, id="none-timeout"),
    pytest.param({"total_timeout": "1"}, id="str-timeout"),
    pytest.param({"total_timeout": float("nan")}, id="nan-timeout"),
    pytest.param({"total_timeout": float("inf")}, id="inf-timeout"),
    pytest.param({"total_timeout": float("-inf")}, id="neg-inf-timeout"),
    pytest.param({"max_attempts": 0}, id="zero-attempts"),
    pytest.param({"max_attempts": -1}, id="negative-attempts"),
    pytest.param({"max_attempts": "3"}, id="str-attempts"),
    pytest.param({"max_attempts": 1.5}, id="float-attempts"),
    pytest.param({"base_delay": -0.1}, id="negative-base-delay"),
    pytest.param({"base_delay": float("nan")}, id="nan-base-delay"),
    pytest.param({"base_delay": float("inf")}, id="inf-base-delay"),
    pytest.param({"base_delay": float("-inf")}, id="neg-inf-base-delay"),
    pytest.param({"max_delay": -0.1}, id="negative-max-delay"),
    pytest.param({"max_delay": float("nan")}, id="nan-max-delay"),
    pytest.param({"max_delay": float("inf")}, id="inf-max-delay"),
    pytest.param({"max_delay": float("-inf")}, id="neg-inf-max-delay"),
    pytest.param({"base_delay": 0.2, "max_delay": 0.1}, id="base-delay-exceeds-max"),
])
def test_post_json_with_retry_invalid_args_rejected_before_request(overrides):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"content": "unexpected"})

    policy_fields = {"max_attempts": 3, "base_delay": 0.05, "max_delay": 0.5}
    call_fields = {"idempotency_key": "req-ok", "total_timeout": 1}
    for key, value in overrides.items():
        if key in policy_fields:
            policy_fields[key] = value
        else:
            call_fields[key] = value

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                retry_policy=RetryPolicy(**policy_fields),
                **call_fields,
            )

    with pytest.raises(ValueError):
        asyncio.run(scenario())

    assert calls == []


def test_post_json_with_retry_keeps_client_open():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/chat":
            return httpx.Response(200, json={"content": "hello"})
        return httpx.Response(200, json={"status": "ok"})

    async def scenario():
        async with make_client(handler) as client:
            result = await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-3",
                retry_policy=RetryPolicy(),
                total_timeout=1,
            )
            health = await client.get("/health")
            return result, health

    result, health = asyncio.run(scenario())

    assert result == {"content": "hello"}
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}


def test_post_json_with_retry_transport_error_until_max_attempts():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectError("connect failed", request=request)

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-4",
                retry_policy=RetryPolicy(max_attempts=2, base_delay=0, max_delay=0),
                total_timeout=1,
            )

    with pytest.raises(httpx.ConnectError):
        asyncio.run(scenario())

    assert len(calls) == 2


def test_post_json_with_retry_backoff_capped_by_max_delay():
    calls: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(time.monotonic())
        return httpx.Response(503)

    async def scenario():
        async with make_client(handler) as client:
            return await post_json_with_retry(
                client,
                "/v1/chat",
                {"prompt": "hi"},
                idempotency_key="req-5",
                retry_policy=RetryPolicy(max_attempts=3, base_delay=0.05, max_delay=0.06),
                total_timeout=1,
            )

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(scenario())

    assert len(calls) == 3
    first_gap = calls[1] - calls[0]
    second_gap = calls[2] - calls[1]
    assert first_gap >= 0.05 * 0.9, first_gap
    assert second_gap >= 0.06 * 0.9, second_gap
    assert second_gap < 0.09, second_gap  # 封顶生效，而不是指数退避的 0.10
