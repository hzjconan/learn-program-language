"""A12 实战：DeepSeek 流式调用入口。"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from contextlib import aclosing

import httpx

from a12_stream_client import deepseek_chunks, stream_events

URL = "https://api.deepseek.com/chat/completions"

PAYLOAD: dict[str, object] = {
    "model": "deepseek-flash",
    "messages": [{"role": "user", "content": "只回复Python"}],
    "stream": True,
    "thinking": {"type": "disabled"},
    "max_tokens": 32,
}


async def main(first_only: bool) -> None:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        sys.exit("DEEPSEEK_API_KEY 未设置，未发起请求")

    headers = {"Authorization": f"Bearer {api_key}"}
    timeout = httpx.Timeout(30.0, connect=10.0)

    async with httpx.AsyncClient(headers=headers, timeout=timeout) as client:
        async with asyncio.timeout(45.0):
            async with aclosing(
                stream_events(deepseek_chunks(client, URL, PAYLOAD))
            ) as events:
                async for event in events:
                    if event.type == "delta":
                        print(event.text, end="", flush=True)
                        if first_only:
                            print("\n本地提前停止")
                            return
                        continue
                    print("\n[完成]")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DeepSeek 流式调用演示")
    parser.add_argument(
        "--first-only",
        action="store_true",
        help="收到首个 delta 后本地停止，不等服务端完成",
    )
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main(parse_args().first_only))
