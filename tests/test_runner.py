from __future__ import annotations

import asyncio
import unittest
from pathlib import Path

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.runner import CommandRunner


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_all_escalates_an_owned_process_that_ignores_term(self) -> None:
        runner = CommandRunner()
        task = asyncio.create_task(
            runner.run(
                [str(Path("/bin/sh")), "-c", "trap '' TERM; while :; do sleep 1; done"],
            )
        )
        for _ in range(100):
            if runner._processes:  # the assertion is specifically about tracked children
                break
            await asyncio.sleep(0.01)
        self.assertTrue(runner._processes)

        await asyncio.wait_for(runner.cancel_all(grace_seconds=0.01), timeout=1.0)

        result = await asyncio.gather(task, return_exceptions=True)
        self.assertIsInstance(result[0], PluginError)


if __name__ == "__main__":
    unittest.main()
