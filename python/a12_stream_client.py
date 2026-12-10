import asyncio
from dataclasses import dataclass
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Literal
from contextlib import aclosing
import httpx
from typing import Any
import json

@dataclass
class StreamEvent:
    type: Literal["delta", "done"]
    text: str | None = None

class StreamProtocolError(ValueError):
    pass

async def stream_events(
    chunks: AsyncGenerator[str, None],
) -> AsyncIterator[StreamEvent]:
    async with aclosing(chunks) as stream:
        async for chunk in stream:
            if chunk == "":
                continue
            yield StreamEvent(type="delta", text=chunk)

    yield StreamEvent(type="done")


async def iter_sse_data(
    lines: AsyncIterator[str],
) -> AsyncIterator[str]:
    data: list[str] = []
    async for line in lines:
        line = line.removesuffix("\n").removesuffix("\r")
        if line == "":
            if data:
                yield "\n".join(data)
                data = []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if field != "data":
            continue
        if value.startswith(" "):
            value = value[1:]
        data.append(value)

async def model_chunks(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
) -> AsyncGenerator[str, None]:
    async with client.stream("POST", url, json=payload) as stream:
        stream.raise_for_status()
        done = False
        async with aclosing(iter_sse_data(stream.aiter_lines())) as chunks:
            async for chunk in chunks:
                if chunk == "[DONE]":
                    done = True
                    return
                try:
                    jsond = json.loads(chunk)
                    if not isinstance(jsond, dict):
                        raise StreamProtocolError("Invalid JSON object")
                except json.JSONDecodeError:
                    raise StreamProtocolError("JSON decode error")
                if "text" not in jsond:
                    raise StreamProtocolError("Missing text field")
                if not isinstance(jsond["text"], str):
                    raise StreamProtocolError("Invalid text field")
                yield jsond["text"]
            if not done:
                raise StreamProtocolError("Missing DONE event")

async def deepseek_chunks(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
) -> AsyncGenerator[str, None]:
    async with client.stream("POST", url, json=payload) as stream:
        stream.raise_for_status()
        done = False
        async with aclosing(iter_sse_data(stream.aiter_lines())) as chunks:
            async for chunk in chunks:
                if chunk == "[DONE]":
                    done = True
                    return
                try:
                    jsond = json.loads(chunk)
                except json.JSONDecodeError:
                    raise StreamProtocolError("JSON decode error")
                if not isinstance(jsond, dict):
                    raise StreamProtocolError("Invalid JSON object")
                choices = jsond.get("choices")
                if not isinstance(choices, list) or not choices:
                    raise StreamProtocolError("Invalid choices field")
                choice = choices[0]
                if not isinstance(choice, dict):
                    raise StreamProtocolError("Invalid choice item")
                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    raise StreamProtocolError("Invalid delta field")
                if "content" not in delta or delta["content"] is None:
                    continue
                content = delta["content"]
                if not isinstance(content, str):
                    raise StreamProtocolError("Invalid content field")
                yield content
            if not done:
                raise StreamProtocolError("Missing DONE event")