import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, suppress

import httpx
import pytest

from a12_stream_client import (
    StreamEvent,
    StreamProtocolError,
    deepseek_chunks,
    iter_sse_data,
    model_chunks,
    stream_events,
)


@pytest.mark.parametrize(
    ("pieces", "expected"),
    [
        (
            ["Py", "", "thon", " ", "\n"],
            [
                StreamEvent(type="delta", text="Py"),
                StreamEvent(type="delta", text="thon"),
                StreamEvent(type="delta", text=" "),
                StreamEvent(type="delta", text="\n"),
                StreamEvent(type="done", text=None),
            ],
        ),
        ([], [StreamEvent(type="done", text=None)]),
        (["", ""], [StreamEvent(type="done", text=None)]),
    ],
)
def test_stream_events_normal(pieces: list[str], expected: list[StreamEvent]):
    closed = False

    async def source() -> AsyncGenerator[str, None]:
        nonlocal closed
        try:
            for piece in pieces:
                yield piece
        finally:
            closed = True

    async def scenario() -> list[StreamEvent]:
        received: list[StreamEvent] = []
        async with aclosing(stream_events(source())) as events:
            async for event in events:
                if event.type == "done":
                    assert closed is True
                    assert event.text is None
                received.append(event)
        return received

    assert asyncio.run(scenario()) == expected


def test_stream_events_source_failure():
    failure = RuntimeError("connection lost")
    closed = False

    async def source() -> AsyncGenerator[str, None]:
        nonlocal closed
        try:
            yield "Py"
            raise failure
        finally:
            await asyncio.sleep(0)
            closed = True

    async def scenario() -> None:
        received: list[StreamEvent] = []

        with pytest.raises(RuntimeError, match="connection lost") as excinfo:
            async with aclosing(stream_events(source())) as events:
                async for event in events:
                    received.append(event)

        assert excinfo.value is failure
        assert received == [StreamEvent(type="delta", text="Py")]
        assert all(event.type != "done" for event in received)
        assert closed is True

    asyncio.run(scenario())


def test_stream_events_lazy_and_early_close():
    read: list[str] = []
    closed = False

    async def source() -> AsyncGenerator[str, None]:
        nonlocal closed
        try:
            for piece in ["Py", "thon"]:
                read.append(piece)
                yield piece
        finally:
            await asyncio.sleep(0)
            closed = True

    async def scenario() -> None:
        events = stream_events(source())
        assert read == []

        async with aclosing(events) as stream:
            first = await anext(stream)
            assert first == StreamEvent(type="delta", text="Py")
            assert read == ["Py"]
            assert closed is False

        assert closed is True
        assert read == ["Py"]

        with pytest.raises(StopAsyncIteration):
            await anext(events)

    asyncio.run(scenario())


def test_stream_events_consumer_failure_closes_source():
    failure = ValueError("display failed")
    read: list[str] = []
    closed = False

    async def source() -> AsyncGenerator[str, None]:
        nonlocal closed
        try:
            for piece in ["Py", "thon"]:
                read.append(piece)
                yield piece
        finally:
            await asyncio.sleep(0)
            closed = True

    async def scenario() -> None:
        received: list[StreamEvent] = []

        with pytest.raises(ValueError, match="display failed") as excinfo:
            async with aclosing(stream_events(source())) as events:
                async for event in events:
                    received.append(event)
                    raise failure

        assert excinfo.value is failure
        assert received == [StreamEvent(type="delta", text="Py")]
        assert read == ["Py"]
        assert closed is True

    asyncio.run(scenario())


def test_stream_events_cancelled_while_waiting():
    read: list[str] = []
    closed = False
    waiting = asyncio.Event()
    never = asyncio.Event()

    async def source() -> AsyncGenerator[str, None]:
        nonlocal closed
        try:
            read.append("Py")
            yield "Py"
            waiting.set()
            await never.wait()
            read.append("thon")
            yield "thon"
        finally:
            await asyncio.sleep(0)
            closed = True

    async def scenario() -> None:
        received: list[StreamEvent] = []

        async def consume() -> None:
            async with aclosing(stream_events(source())) as events:
                async for event in events:
                    received.append(event)

        task = asyncio.create_task(consume())
        try:
            await asyncio.wait_for(waiting.wait(), timeout=1)
            assert received == [StreamEvent(type="delta", text="Py")]
            assert closed is False

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=1)
        finally:
            never.set()
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

        assert received == [StreamEvent(type="delta", text="Py")]
        assert read == ["Py"]
        assert closed is True

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (
            ["data: first", "data: second", "", "data: third", ""],
            ["first\nsecond", "third"],
        ),
        (["data:  A ", ""], [" A "]),
        (["data:", "", "data", ""], ["", ""]),
        ([": ping", "event: chunk", "DATA: ignored", ""], []),
        (["data: complete", "", "data: unfinished"], ["complete"]),
        ([], []),
    ],
)
def test_iter_sse_data(lines: list[str], expected: list[str]):
    async def source() -> AsyncGenerator[str, None]:
        for line in lines:
            yield line

    async def scenario() -> list[str]:
        return [value async for value in iter_sse_data(source())]

    assert asyncio.run(scenario()) == expected


class MockByteStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks
        self.closed = False
        self.reads = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            self.reads += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


def test_model_chunks_full_chain():
    body = MockByteStream(
        [
            b'data: {"text":"Py',
            b'thon"}\n\ndata: {"text":"',
            b"\xe4",
            b'\xbd\xa0"}\n\ndata: [DONE]\n\n',
        ]
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=body)

    async def scenario() -> None:
        payload = {"prompt": "你好"}
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            received: list[StreamEvent] = []
            async with aclosing(
                stream_events(
                    model_chunks(client, "https://example.test/v1/stream", payload)
                )
            ) as events:
                async for event in events:
                    if event.type == "done":
                        assert body.closed is True
                    received.append(event)

            assert received == [
                StreamEvent(type="delta", text="Python"),
                StreamEvent(type="delta", text="你"),
                StreamEvent(type="done", text=None),
            ]
            assert len(requests) == 1
            assert requests[0].method == "POST"
            assert json.loads(requests[0].content) == payload
            assert client.is_closed is False

    asyncio.run(scenario())


def test_deepseek_chunks_full_chain():
    body = MockByteStream(
        [
            'data: {"choices":[{"delta":{"role":"assistant","content":""}}]}\n\n'.encode(),
            'data: {"choices":[{"delta":{"reasoning_content":"thinking","content":null}}]}\n\n'.encode(),
            'data: {"choices":[{"delta":{"content":"你"}}]}\n\n'.encode(),
            'data: {"choices":[{"delta":{"content":" "}}]}\n\n'.encode(),
            'data: {"choices":[{"delta":{"content":"好"}}]}\n\n'.encode(),
            'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'.encode(),
            b"data: [DONE]\n\n",
            b"data: not-json\n\n",
        ]
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=body)

    async def scenario() -> None:
        payload = {
            "model": "deepseek-chat",
            "messages": [{"role": "user", "content": "你好"}],
            "stream": True,
        }
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            received: list[StreamEvent] = []
            async with aclosing(
                stream_events(
                    deepseek_chunks(
                        client, "https://example.test/v1/chat/completions", payload
                    )
                )
            ) as events:
                async for event in events:
                    if event.type == "done":
                        assert body.closed is True
                    received.append(event)

            assert received == [
                StreamEvent(type="delta", text="你"),
                StreamEvent(type="delta", text=" "),
                StreamEvent(type="delta", text="好"),
                StreamEvent(type="done", text=None),
            ]
            assert body.reads == 7
            assert len(requests) == 1
            assert requests[0].method == "POST"
            assert json.loads(requests[0].content) == payload
            assert client.is_closed is False

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "data",
    [
        "{",
        "[]",
        "null",
        "{}",
        '{"choices":null}',
        '{"choices":[]}',
        '{"choices":{}}',
        '{"choices":[1]}',
        '{"choices":[{}]}',
        '{"choices":[{"delta":null}]}',
        '{"choices":[{"delta":[]}]}',
        '{"choices":[{"delta":{"content":1}}]}',
        '{"choices":[{"delta":{"content":true}}]}',
        '{"choices":[{"delta":{"content":["Py"]}}]}',
        '{"choices":[{"delta":{"content":{"text":"Py"}}}]}',
    ],
)
def test_deepseek_chunks_invalid_payload(data: str):
    body = MockByteStream(
        [
            'data: {"choices":[{"delta":{"content":"Py"}}]}\n\n'.encode(),
            f"data: {data}\n\n".encode(),
            b"data: [DONE]\n\n",
        ]
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=body)

    async def scenario() -> None:
        payload = {
            "model": "deepseek-chat",
            "messages": [{"role": "user", "content": "你好"}],
            "stream": True,
        }
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            received: list[StreamEvent] = []
            with pytest.raises(StreamProtocolError):
                async with aclosing(
                    stream_events(
                        deepseek_chunks(
                            client, "https://example.test/v1/chat/completions", payload
                        )
                    )
                ) as events:
                    async for event in events:
                        received.append(event)

            assert received == [StreamEvent(type="delta", text="Py")]
            assert body.closed is True
            assert client.is_closed is False
            assert len(requests) == 1
            assert requests[0].method == "POST"
            assert json.loads(requests[0].content) == payload

    asyncio.run(scenario())


@pytest.mark.parametrize("tail", [b"", b"data: [DONE]\n"])
def test_model_chunks_missing_complete_done(tail: bytes):
    first = b'data: {"text":"Py"}\n\n'
    body = MockByteStream([first, tail] if tail else [first])
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=body)

    async def scenario() -> None:
        payload = {"prompt": "你好"}
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            received: list[StreamEvent] = []
            with pytest.raises(StreamProtocolError):
                async with aclosing(
                    stream_events(
                        model_chunks(client, "https://example.test/v1/stream", payload)
                    )
                ) as events:
                    async for event in events:
                        received.append(event)

            assert received == [StreamEvent(type="delta", text="Py")]
            assert body.closed is True
            assert client.is_closed is False
            assert len(requests) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "payload",
    ["{", "[]", "null", "123", "{}", '{"text":null}', '{"text":1}', '{"text":true}'],
)
def test_model_chunks_invalid_payload(payload: str):
    body = MockByteStream(
        [f'data: {{"text":"Py"}}\n\ndata: {payload}\n\ndata: [DONE]\n\n'.encode()]
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=body)

    async def scenario() -> None:
        data = {"prompt": "你好"}
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            received: list[StreamEvent] = []
            with pytest.raises(StreamProtocolError):
                async with aclosing(
                    stream_events(
                        model_chunks(client, "https://example.test/v1/stream", data)
                    )
                ) as events:
                    async for event in events:
                        received.append(event)

            assert received == [StreamEvent(type="delta", text="Py")]
            assert body.closed is True
            assert client.is_closed is False
            assert len(requests) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [400, 503])
def test_model_chunks_http_error(status: int):
    body = MockByteStream([b'data: {"text":"Py"}\n\n'])
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, stream=body)

    async def scenario() -> None:
        payload = {"prompt": "你好"}
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            received: list[StreamEvent] = []
            with pytest.raises(httpx.HTTPStatusError) as excinfo:
                async with aclosing(
                    stream_events(
                        model_chunks(client, "https://example.test/v1/stream", payload)
                    )
                ) as events:
                    async for event in events:
                        received.append(event)

            assert excinfo.value.response.status_code == status
            assert received == []
            assert body.reads == 0
            assert body.closed is True
            assert client.is_closed is False
            assert len(requests) == 1

    asyncio.run(scenario())


def test_model_chunks_early_close_after_first_chunk():
    body = MockByteStream(
        [
            b'data: {"text":"Py"}\n\n',
            b'data: {"text":"thon"}\n\ndata: [DONE]\n\n',
        ]
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=body)

    async def scenario() -> None:
        payload = {"prompt": "你好"}
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            events = stream_events(
                model_chunks(client, "https://example.test/v1/stream", payload)
            )
            assert requests == []
            assert body.reads == 0

            async with aclosing(events) as stream:
                first = await anext(stream)
                assert first == StreamEvent(type="delta", text="Py")
                assert body.reads == 1
                assert body.closed is False

            assert body.closed is True
            assert body.reads == 1
            assert len(requests) == 1
            assert client.is_closed is False

            with pytest.raises(StopAsyncIteration):
                await anext(events)

    asyncio.run(scenario())


class FailingByteStream(httpx.AsyncByteStream):
    def __init__(self, first: bytes, error: Exception) -> None:
        self._first = first
        self._error = error
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self._first
        raise self._error

    async def aclose(self) -> None:
        await asyncio.sleep(0)
        self.closed = True


def test_model_chunks_transport_error_after_first_chunk():
    failure = httpx.ReadError("connection lost")
    body = FailingByteStream(b'data: {"text":"Py"}\n\n', failure)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=body)

    async def scenario() -> None:
        payload = {"prompt": "你好"}
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            received: list[StreamEvent] = []
            with pytest.raises(httpx.ReadError) as excinfo:
                async with aclosing(
                    stream_events(
                        model_chunks(client, "https://example.test/v1/stream", payload)
                    )
                ) as events:
                    async for event in events:
                        received.append(event)

            assert excinfo.value is failure
            assert received == [StreamEvent(type="delta", text="Py")]
            assert body.closed is True
            assert client.is_closed is False
            assert len(requests) == 1

    asyncio.run(scenario())


class BlockingByteStream(httpx.AsyncByteStream):
    def __init__(self, waiting: asyncio.Event, never: asyncio.Event) -> None:
        self._waiting = waiting
        self._never = never
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'data: {"text":"Py"}\n\n'
        self._waiting.set()
        await self._never.wait()
        yield b'data: {"text":"thon"}\n\ndata: [DONE]\n\n'

    async def aclose(self) -> None:
        await asyncio.sleep(0)
        self.closed = True


def test_model_chunks_cancelled_while_waiting_for_chunk():
    waiting = asyncio.Event()
    never = asyncio.Event()
    body = BlockingByteStream(waiting, never)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=body)

    async def scenario() -> None:
        payload = {"prompt": "你好"}
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            received: list[StreamEvent] = []

            async def consume() -> None:
                async with aclosing(
                    stream_events(
                        model_chunks(client, "https://example.test/v1/stream", payload)
                    )
                ) as events:
                    async for event in events:
                        received.append(event)

            task = asyncio.create_task(consume())
            try:
                await asyncio.wait_for(waiting.wait(), timeout=1)
                assert received == [StreamEvent(type="delta", text="Py")]

                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=1)
            finally:
                never.set()
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

            assert received == [StreamEvent(type="delta", text="Py")]
            assert body.closed is True
            assert client.is_closed is False
            assert len(requests) == 1

    asyncio.run(scenario())
