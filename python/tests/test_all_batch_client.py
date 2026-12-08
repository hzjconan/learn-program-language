import pytest
from a11_batch_client import run_one, run_batch
import asyncio
from a11_batch_client import BatchRequest, ModelCallError, RetryableModelError

@pytest.mark.parametrize("batch_request, model_output",
[
    (BatchRequest(request_id="123", prompt="hello"), "hello"),
    (BatchRequest(request_id="456", prompt="请回答"), ""),

])
def test_run_one(batch_request: BatchRequest, model_output: str):
    llm_called = 0
    received_requests = []
    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        received_requests.append(batch_request)
        return model_output

    async def scenario():
        semaphore=asyncio.Semaphore(1)
        return await run_one(batch_request, call_model, semaphore=semaphore)

    result = asyncio.run(scenario())
    assert result.status == "success"
    assert result.output == model_output
    assert result.attempts == 1
    assert result.request_id == batch_request.request_id
    assert result.error is None
    assert llm_called == 1
    assert received_requests == [batch_request]

def test_run_one_fail():
    llm_called = 0
    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        raise ModelCallError("service unavailable")

    batch_request = BatchRequest(request_id="123", prompt="hello")
    async def scenario():
        semaphore=asyncio.Semaphore(1)
        return await run_one(batch_request, call_model, semaphore=semaphore, max_attempts=3, retry_delay=0)

    result = asyncio.run(scenario())
    assert result.status == "error"
    assert result.output is None
    assert result.attempts == 1
    assert result.request_id == batch_request.request_id
    assert result.error == "service unavailable"
    assert llm_called == 1

def test_run_one_exception():
    llm_called = 0
    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        raise TypeError("model bug")

    async def scenario():
        semaphore=asyncio.Semaphore(1)
        return await run_one(BatchRequest(request_id="123", prompt="hello"), call_model, semaphore=semaphore)

    with pytest.raises(TypeError, match="model bug"):
        asyncio.run(scenario())
    assert llm_called == 1

def test_run_one_cancel():
    start_1 = asyncio.Event()
    start_2 = asyncio.Event()
    async def call_model(batch_request: BatchRequest) -> str:
        start_1.set()
        await start_2.wait()
        return "hello"

    semaphore=asyncio.Semaphore(1)
    async def scenario():
        task_1 = asyncio.create_task(run_one(BatchRequest(request_id="123", prompt="hello"), call_model, semaphore=semaphore))
        await start_1.wait()
        task_1.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task_1
        start_2.set()
        await asyncio.wait_for(semaphore.acquire(), timeout=1.0)
        semaphore.release()

    asyncio.run(scenario())

def test_run_one_cancel_while_wait_semaphore():
    semaphore=asyncio.Semaphore(1)

    llm_called = 0
    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        return "hello"

    async def scenario():
        await semaphore.acquire()
        task = asyncio.create_task(run_one(BatchRequest(request_id="123", prompt="hello"), call_model, semaphore=semaphore))
        await asyncio.sleep(0)
        assert not task.done()
        assert llm_called == 0

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert llm_called == 0
        assert semaphore.locked()
        semaphore.release()


    asyncio.run(scenario())


def test_run_one_semaphore2():
    semaphore = asyncio.Semaphore(2)
    two_entered = asyncio.Event()
    allow_finish = asyncio.Event()
    active = 0
    peak = 0
    calls = []

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        calls.append(batch_request.request_id)
        if active == 2:
            two_entered.set()
        try:
            await allow_finish.wait()
            return batch_request.prompt
        finally:
            active -= 1

    requests = [BatchRequest(request_id=str(i), prompt=f"prompt-{i}") for i in range(1, 5)]

    async def scenario():
        tasks = [asyncio.create_task(run_one(r, call_model, semaphore=semaphore)) for r in requests]
        try:
            await asyncio.wait_for(two_entered.wait(), timeout=1.0)
            await asyncio.sleep(0)
            assert active == 2
            allow_finish.set()
            results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=1.0)
            return results
        finally:
            allow_finish.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    results = asyncio.run(scenario())
    assert active == 0
    assert peak == 2
    assert [r.output for r in results] == [r.prompt for r in requests]
    assert all(r.status == "success" and r.attempts == 1 and r.error is None for r in results)
    assert len(calls) == 4
    assert sorted(calls) == sorted(r.request_id for r in requests)


def test_run_one_retry_then_success():
    batch_request = BatchRequest(request_id="retry-1", prompt="hello")
    received_requests = []
    llm_called = 0

    async def call_model(request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        received_requests.append(request)
        if llm_called == 1:
            raise RetryableModelError("temporary failure")
        return "recovered"

    async def scenario():
        semaphore = asyncio.Semaphore(1)
        return await run_one(batch_request, call_model, semaphore=semaphore, max_attempts=3, retry_delay=0)

    result = asyncio.run(scenario())
    assert result.status == "success"
    assert result.output == "recovered"
    assert result.error is None
    assert result.request_id == "retry-1"
    assert result.attempts == 2
    assert llm_called == 2
    assert received_requests == [batch_request, batch_request]


def test_run_one_retry_exhausted():
    batch_request = BatchRequest(request_id="retry-2", prompt="hello")
    llm_called = 0

    async def call_model(request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        raise RetryableModelError(f"failure-{llm_called}")

    async def scenario():
        semaphore = asyncio.Semaphore(1)
        return await run_one(batch_request, call_model, semaphore=semaphore, max_attempts=3, retry_delay=0)

    result = asyncio.run(scenario())
    assert result.status == "error"
    assert result.output is None
    assert result.request_id == "retry-2"
    assert result.error == "failure-3"
    assert result.attempts == 3
    assert llm_called == 3


def test_run_one_retry_backoff_releases_semaphore():
    semaphore = asyncio.Semaphore(1)
    failed = asyncio.Event()
    a_calls = 0
    b_calls = 0

    async def call_model(request: BatchRequest) -> str:
        nonlocal a_calls, b_calls
        if request.request_id == "A":
            a_calls += 1
            failed.set()
            raise RetryableModelError("temporary failure")
        b_calls += 1
        return "B-ok"

    async def scenario():
        task_a = asyncio.create_task(
            run_one(
                BatchRequest(request_id="A", prompt="a"),
                call_model,
                semaphore=semaphore,
                max_attempts=3,
                retry_delay=60,
                total_timeout=5,
            )
        )
        try:
            await failed.wait()
            result_b = await asyncio.wait_for(
                run_one(BatchRequest(request_id="B", prompt="b"), call_model, semaphore=semaphore),
                timeout=1.0,
            )
            assert result_b.status == "success"
            assert result_b.output == "B-ok"
            assert result_b.attempts == 1
            assert b_calls == 1
            assert not task_a.done()
            assert a_calls == 1
        finally:
            task_a.cancel()
            await asyncio.gather(task_a, return_exceptions=True)

    asyncio.run(scenario())


def test_run_one_timeout_during_backoff():
    semaphore = asyncio.Semaphore(1)
    llm_called = 0

    async def call_model(request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        raise RetryableModelError("temporary failure")

    async def scenario():
        return await asyncio.wait_for(
            run_one(
                BatchRequest(request_id="timeout-backoff", prompt="hello"),
                call_model,
                semaphore=semaphore,
                max_attempts=3,
                retry_delay=60,
                total_timeout=0.02,
            ),
            timeout=1.0,
        )

    result = asyncio.run(scenario())
    assert result.request_id == "timeout-backoff"
    assert result.status == "timeout"
    assert result.output is None
    assert result.error
    assert result.attempts == 1
    assert llm_called == 1


def test_run_one_cancel_during_backoff():
    semaphore = asyncio.Semaphore(1)
    failed = asyncio.Event()
    llm_called = 0

    async def call_model(request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        failed.set()
        raise RetryableModelError("temporary failure")

    async def scenario():
        task = asyncio.create_task(
            run_one(
                BatchRequest(request_id="cancel-backoff", prompt="hello"),
                call_model,
                semaphore=semaphore,
                max_attempts=3,
                retry_delay=60,
                total_timeout=5,
            )
        )
        try:
            await asyncio.wait_for(failed.wait(), timeout=1.0)
            assert not task.done()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            assert llm_called == 1
            await asyncio.wait_for(semaphore.acquire(), timeout=1.0)
            semaphore.release()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_run_one_timeout_while_waiting_semaphore():
    semaphore = asyncio.Semaphore(1)
    llm_called = 0

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        return "hello"

    batch_request = BatchRequest(request_id="timeout-1", prompt="hello")

    async def scenario():
        await semaphore.acquire()
        try:
            return await asyncio.wait_for(
                run_one(batch_request, call_model, semaphore=semaphore, total_timeout=0.02),
                timeout=1.0,
            )
        finally:
            assert semaphore.locked()
            semaphore.release()

    result = asyncio.run(scenario())
    assert result.request_id == "timeout-1"
    assert result.status == "timeout"
    assert result.output is None
    assert result.error
    assert result.attempts == 0
    assert llm_called == 0


def test_run_one_timeout_during_model_call():
    semaphore = asyncio.Semaphore(1)
    never = asyncio.Event()
    llm_called = 0
    cleanup_done = False

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called, cleanup_done
        llm_called += 1
        try:
            await never.wait()
            return "hello"
        finally:
            cleanup_done = True

    batch_request = BatchRequest(request_id="timeout-2", prompt="hello")

    async def scenario():
        result = await asyncio.wait_for(
            run_one(batch_request, call_model, semaphore=semaphore, total_timeout=0.02),
            timeout=1.0,
        )
        await asyncio.wait_for(semaphore.acquire(), timeout=1.0)
        semaphore.release()
        return result

    result = asyncio.run(scenario())
    assert result.request_id == "timeout-2"
    assert result.status == "timeout"
    assert result.output is None
    assert result.error
    assert result.attempts == 1
    assert llm_called == 1
    assert cleanup_done


def test_run_one_model_timeout_error_propagates():
    semaphore = asyncio.Semaphore(1)
    original_error = TimeoutError("model internal timeout")
    llm_called = 0

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        raise original_error

    batch_request = BatchRequest(request_id="123", prompt="hello")

    async def scenario():
        return await run_one(batch_request, call_model, semaphore=semaphore)

    with pytest.raises(TimeoutError, match="model internal timeout") as exc_info:
        asyncio.run(scenario())
    assert exc_info.value is original_error
    assert llm_called == 1


@pytest.mark.parametrize("total_timeout", [
    0,
    -1,
    float("inf"),
    float("-inf"),
    float("nan"),
    True,
    False,
    None,
    "1",
])
def test_run_one_rejects_invalid_total_timeout(total_timeout):
    semaphore = asyncio.Semaphore(1)
    llm_called = 0

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        return "hello"

    batch_request = BatchRequest(request_id="123", prompt="hello")

    async def scenario():
        return await run_one(batch_request, call_model, semaphore=semaphore, total_timeout=total_timeout)

    with pytest.raises(ValueError):
        asyncio.run(scenario())
    assert llm_called == 0


@pytest.mark.parametrize("max_attempts", [
    0,
    -1,
    1.5,
    True,
    False,
    None,
    "3",
    float("inf"),
    float("nan"),
])
def test_run_one_rejects_invalid_max_attempts(max_attempts):
    semaphore = asyncio.Semaphore(1)
    llm_called = 0

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        return "hello"

    batch_request = BatchRequest(request_id="123", prompt="hello")

    async def scenario():
        return await run_one(batch_request, call_model, semaphore=semaphore, max_attempts=max_attempts)

    with pytest.raises(ValueError):
        asyncio.run(scenario())
    assert llm_called == 0


@pytest.mark.parametrize("retry_delay", [
    -1,
    float("inf"),
    float("-inf"),
    float("nan"),
    True,
    False,
    None,
    "0.1",
])
def test_run_one_rejects_invalid_retry_delay(retry_delay):
    semaphore = asyncio.Semaphore(1)
    llm_called = 0

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        return "hello"

    batch_request = BatchRequest(request_id="123", prompt="hello")

    async def scenario():
        return await run_one(batch_request, call_model, semaphore=semaphore, retry_delay=retry_delay)

    with pytest.raises(ValueError):
        asyncio.run(scenario())
    assert llm_called == 0


def test_run_batch_preserves_input_order_with_duplicate_ids():
    shared_id = "same-id"
    requests = [
        BatchRequest(request_id=shared_id, prompt="A"),
        BatchRequest(request_id="b-id", prompt="B"),
        BatchRequest(request_id=shared_id, prompt="C"),
    ]
    snapshot = [BatchRequest(request_id=r.request_id, prompt=r.prompt) for r in requests]
    c_done = asyncio.Event()
    completed = []
    calls = {"A": 0, "B": 0, "C": 0}

    async def call_model(request: BatchRequest) -> str:
        calls[request.prompt] += 1
        if request.prompt == "A":
            await c_done.wait()
        completed.append(request.prompt)
        if request.prompt == "C":
            c_done.set()
        return f"out-{request.prompt}"

    async def scenario():
        return await asyncio.wait_for(run_batch(requests, call_model, max_concurrency=3), timeout=1.0)

    results = asyncio.run(scenario())

    assert completed.index("C") < completed.index("A")
    assert len(results) == 3
    assert [r.request_id for r in results] == [shared_id, "b-id", shared_id]
    assert [r.output for r in results] == ["out-A", "out-B", "out-C"]
    assert all(r.status == "success" and r.attempts == 1 and r.error is None for r in results)
    assert calls == {"A": 1, "B": 1, "C": 1}
    assert requests == snapshot


def test_run_batch_mixed_results():
    never = asyncio.Event()
    calls = {"S": 0, "E": 0, "T": 0, "R": 0}
    requests = [BatchRequest(request_id=p, prompt=p) for p in "SETR"]

    async def call_model(request: BatchRequest) -> str:
        calls[request.prompt] += 1
        if request.prompt == "S":
            return "s-ok"
        elif request.prompt == "E":
            raise ModelCallError("fatal")
        elif request.prompt == "T":
            await never.wait()
            return "t-ok"
        elif calls["R"] == 1:
            raise RetryableModelError("temporary")
        return "r-ok"

    async def scenario():
        return await asyncio.wait_for(
            run_batch(requests, call_model, max_concurrency=4, max_attempts=3, retry_delay=0, total_timeout=0.05),
            timeout=1.0,
        )

    results = asyncio.run(scenario())

    assert len(results) == 4
    assert [r.request_id for r in results] == ["S", "E", "T", "R"]

    s, e, t, r = results
    assert s.status == "success" and s.output == "s-ok" and s.error is None and s.attempts == 1
    assert e.status == "error" and e.output is None and e.error == "fatal" and e.attempts == 1
    assert t.status == "timeout" and t.output is None and t.error and t.attempts == 1
    assert r.status == "success" and r.output == "r-ok" and r.error is None and r.attempts == 2
    assert calls == {"S": 1, "E": 1, "T": 1, "R": 2}


def test_run_batch_shares_semaphore_across_requests():
    two_entered = asyncio.Event()
    allow_finish = asyncio.Event()
    active = 0
    peak = 0
    calls = []

    async def call_model(request: BatchRequest) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        calls.append(request.request_id)
        if active == 2:
            two_entered.set()
        try:
            await allow_finish.wait()
            return request.prompt
        finally:
            active -= 1

    requests = [BatchRequest(request_id=str(i), prompt=f"prompt-{i}") for i in range(1, 5)]

    async def scenario():
        task = asyncio.create_task(run_batch(requests, call_model, max_concurrency=2))
        try:
            await asyncio.wait_for(two_entered.wait(), timeout=1.0)
            await asyncio.sleep(0)
            assert active == 2
            allow_finish.set()
            return await asyncio.wait_for(task, timeout=1.0)
        finally:
            allow_finish.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    results = asyncio.run(scenario())

    assert active == 0
    assert peak == 2
    assert [r.output for r in results] == [r.prompt for r in requests]
    assert all(r.status == "success" and r.attempts == 1 and r.error is None for r in results)
    assert len(calls) == 4
    assert sorted(calls) == sorted(r.request_id for r in requests)


def test_run_batch_unexpected_error_after_sibling_cleanup():
    started = asyncio.Event()
    never = asyncio.Event()
    cleanup_done = False
    calls = {"A": 0, "B": 0}
    original_error = TypeError("batch bug")

    async def call_model(request: BatchRequest) -> str:
        nonlocal cleanup_done
        calls[request.prompt] += 1
        if request.prompt == "B":
            started.set()
            try:
                await never.wait()
                return "b-ok"
            finally:
                await asyncio.sleep(0)
                cleanup_done = True

        await started.wait()
        raise original_error

    requests = [
        BatchRequest(request_id="A", prompt="A"),
        BatchRequest(request_id="B", prompt="B"),
    ]

    async def scenario():
        task = asyncio.create_task(run_batch(requests, call_model, max_concurrency=2))
        try:
            with pytest.raises(TypeError, match="batch bug") as exc_info:
                await asyncio.wait_for(task, timeout=1.0)

            # 必须在 scenario 内检查，避免 asyncio.run 的收尾替错误实现清理残余任务
            assert exc_info.value is original_error
            assert cleanup_done
            assert calls == {"A": 1, "B": 1}
        finally:
            never.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_run_batch_cancel_only_affects_batch_tasks():
    enter_event = asyncio.Event()
    released = asyncio.Event()
    unrelated_release = asyncio.Event()
    entered_ids = []
    cleanup_ids = []
    calls = []

    async def call_model(request: BatchRequest) -> str:
        calls.append(request.prompt)
        if request.prompt == "C":
            return "c-ok"
        entered_ids.append(request.prompt)
        if len(entered_ids) == 2:
            enter_event.set()
        try:
            await released.wait()
            return f"{request.prompt}-ok"
        finally:
            if request.prompt == "B":
                await asyncio.sleep(0.02)
            cleanup_ids.append(request.prompt)

    async def unrelated() -> str:
        await unrelated_release.wait()
        return "unrelated-done"

    requests = [BatchRequest(request_id=p, prompt=p) for p in "ABC"]

    async def scenario():
        unrelated_task = asyncio.create_task(unrelated())
        batch_task = asyncio.create_task(run_batch(requests, call_model, max_concurrency=2))
        try:
            await asyncio.wait_for(enter_event.wait(), timeout=1.0)
            batch_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(batch_task, timeout=1.0)

            # 以下检查都在 scenario 内完成
            assert sorted(cleanup_ids) == ["A", "B"]
            assert sorted(calls) == ["A", "B"]
            assert not unrelated_task.done()
            assert not unrelated_task.cancelled()

            unrelated_release.set()
            assert await asyncio.wait_for(unrelated_task, timeout=1.0) == "unrelated-done"
        finally:
            released.set()
            if not batch_task.done():
                batch_task.cancel()
                await asyncio.gather(batch_task, return_exceptions=True)
            unrelated_release.set()
            if not unrelated_task.done():
                unrelated_task.cancel()
                await asyncio.gather(unrelated_task, return_exceptions=True)

    asyncio.run(scenario())


def test_run_batch_empty_input_returns_empty():
    llm_called = 0

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        return "hello"

    async def scenario():
        return await run_batch([], call_model)

    results = asyncio.run(scenario())
    assert results == []
    assert llm_called == 0


@pytest.mark.parametrize("requests", [
    [],
    [BatchRequest(request_id="1", prompt="hello")],
], ids=["empty", "single"])
@pytest.mark.parametrize("overrides", [
    {"max_concurrency": 0},
    {"max_concurrency": -1},
    {"max_concurrency": 1.5},
    {"max_concurrency": True},
    {"max_concurrency": False},
    {"max_concurrency": None},
    {"max_concurrency": "2"},
    {"max_concurrency": float("inf")},
    {"max_concurrency": float("nan")},
    {"total_timeout": 0},
    {"max_attempts": 0},
    {"retry_delay": -1},
])
def test_run_batch_rejects_invalid_config(requests, overrides):
    llm_called = 0

    async def call_model(batch_request: BatchRequest) -> str:
        nonlocal llm_called
        llm_called += 1
        return "hello"

    async def scenario():
        return await run_batch(requests, call_model, **overrides)

    with pytest.raises(ValueError):
        asyncio.run(scenario())
    assert llm_called == 0
