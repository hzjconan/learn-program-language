"""A08 主练习：超时、失败或外部取消后，等待本批任务清理完毕。"""

import asyncio
import math


async def run_batch(names: list[str], worker, timeout: float) -> list[str]:
    """worker 是接收 str、返回 str 的 async def，允许抛出异常。

    timeout 约定为有限数值，须 > 0；非法值在创建子任务前抛 ValueError。
    正常时并发执行并按输入顺序返回；合法空输入返回 []。
    整批超时向调用方传播 TimeoutError，worker 普通异常继续传播。
    调用方取消本协程时，继续传播 CancelledError。
    任一路径退出前，取消本函数创建但未结束的任务，并等待全部子任务结束。
    不取消调用方或其他无关任务，不在清理期间返回默认成功结果。
    本轮任务配合取消，finally 不抛新的异常；不处理反复取消的特殊情形。
    """
    # TODO：组合 asyncio.timeout、gather 与 finally 中的取消/等待清理。
    if (
        not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("timeout must be a positive finite number")
    if names is None or names == []:
        return []

    tasks = [asyncio.create_task(worker(name)) for name in names]

    try:
        async with asyncio.timeout(timeout):
         return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

async def demo_worker(name: str) -> str:
    try:
        print("start", name)
        await asyncio.sleep(0)
        return name.lower()
    finally:
        print("cleanup", name)


if __name__ == "__main__":
    print(asyncio.run(run_batch(["A", "B"], demo_worker, 1)))
