from a08_batch import run_batch
import asyncio
import pytest

def test_run_batch_all_success():
    async def worker(name: str) -> str:
        await asyncio.sleep(0)
        return name.lower()

    assert asyncio.run(run_batch(["A", "B", "C"], worker, 1)) == ['a', 'b', 'c']


def test_run_batch_all_one_timeout():
    tasks: list[asyncio.Task] = []
    cleaned = []
    finished = []

    async def worker(name: str) -> str:
        tasks.append(asyncio.current_task())
        try:
            await asyncio.sleep(2 if name == 'B' else 0)
            finished.append(name)
            return name.lower()
        finally:
            await asyncio.sleep(0)
            cleaned.append(name)

    async def scenario():
        with pytest.raises(TimeoutError):
            await run_batch(["A", "B", "C"], worker, 1)

        assert sorted(cleaned) == ['A', 'B', 'C']
        assert all(task.done() for task in tasks)
        assert sorted(finished) == ['A', 'C']

    asyncio.run(scenario())

def test_run_batch_all_one_failed():
    started = asyncio.Event()
    tasks: list[asyncio.Task] = []
    cleaned = []
    finished = []
    error = ValueError("B failed")

    async def worker(name: str) -> str:
        tasks.append(asyncio.current_task())
        try:
            if name == 'A':
                started.set()
                await asyncio.sleep(10)
            else:
                await started.wait()
                raise error
            finished.append(name)
            return name.lower()
        finally:
            await asyncio.sleep(0)
            cleaned.append(name)

    async def scenario():
        with pytest.raises(ValueError) as excinfo:
            await run_batch(["A", "B"], worker, 5)

        assert excinfo.value is error
        assert finished == []
        assert sorted(cleaned) == ['A', 'B']
        assert all(task.done() for task in tasks)

    asyncio.run(scenario())


def test_run_batch_all_one_cancel():
    cancelled = []
    finished = []

    async def worker(name: str) -> str:
            await asyncio.sleep(0)
            if name == 'B':
                cancelled.append('B')
                raise asyncio.CancelledError("B cancelled")
            finished.append(name)
            return name.lower()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_batch(["A", "B", "C"], worker, 1))

    assert cancelled == ['B']
    assert sorted(finished) == ['A', 'C']

def test_run_batch_caller_cancel():
    started = asyncio.Event()
    tasks: list[asyncio.Task] = []
    cleaned = []
    finished = []
    names = ["A", "B", "C"]

    async def worker(name: str) -> str:
        tasks.append(asyncio.current_task())
        if len(tasks) == len(names):
            started.set()
        try:
            await asyncio.sleep(10)
            finished.append(name)
            return name.lower()
        finally:
            await asyncio.sleep(0)
            cleaned.append(name)

    async def scenario():
        batch = asyncio.create_task(run_batch(names, worker, 5))
        await started.wait()
        batch.cancel()

        with pytest.raises(asyncio.CancelledError):
            await batch

        assert batch.cancelled() is True
        assert sorted(cleaned) == sorted(names)
        assert all(task.done() for task in tasks)
        assert finished == []

    asyncio.run(scenario())

def test_run_batch_empty_input():
    async def worker(name):
        raise AssertionError("空输入不应执行 worker")

    assert asyncio.run(run_batch([], worker, 1)) == []


@pytest.mark.parametrize("names, timeout", [
    ([], 0),
    ([], -1),
    (["A"], 0),
    (["A"], -1),
    (["A"], None),
    (["A"], "abc"),
    ([], float("inf")),
    ([], float("nan")),
])
def test_run_batch_all_invalid_args(names: list[str], timeout: float):
    async def worker(name):
        raise AssertionError("此场景不应执行 worker")

    with pytest.raises(ValueError):
        asyncio.run(run_batch(names, worker, timeout))

