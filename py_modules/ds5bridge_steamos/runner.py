from __future__ import annotations

import asyncio
import os
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable

from .errors import PluginError


@dataclass(frozen=True)
class CommandResult:
    stdout: str
    stderr: str
    returncode: int = 0


class CommandRunner:
    def __init__(self) -> None:
        self._processes: set[asyncio.subprocess.Process] = set()

    async def run(
        self,
        arguments: list[str],
        *,
        environment: dict[str, str] | None = None,
        stdin: BinaryIO | None = None,
        stdout: BinaryIO | None = None,
        timeout: float = 900,
        log: Callable[[str], None] | None = None,
        check: bool = True,
    ) -> CommandResult:
        if not arguments or not Path(arguments[0]).is_absolute():
            raise PluginError("unsafe_command", "外部命令必须使用固定绝对路径")
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdin=stdin if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=stdout if stdout is not None else asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment or {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
            start_new_session=True,
        )
        self._processes.add(process)
        captured_stdout: list[bytes] = []
        captured_stderr: list[bytes] = []

        async def consume(stream: asyncio.StreamReader | None, destination: list[bytes]) -> None:
            if stream is None:
                return
            while True:
                line = await stream.readline()
                if not line:
                    return
                destination.append(line)
                if log is not None:
                    log(line.decode("utf-8", errors="replace"))

        consumers = [asyncio.create_task(consume(process.stderr, captured_stderr))]
        if stdout is None:
            consumers.append(asyncio.create_task(consume(process.stdout, captured_stdout)))
        try:
            await asyncio.wait_for(process.wait(), timeout=timeout)
            await asyncio.gather(*consumers)
        except TimeoutError as error:
            self._terminate(process)
            await process.wait()
            for consumer in consumers:
                consumer.cancel()
            raise PluginError("command_timeout", f"命令执行超时：{Path(arguments[0]).name}") from error
        except asyncio.CancelledError:
            self._terminate(process)
            await process.wait()
            for consumer in consumers:
                consumer.cancel()
            raise
        finally:
            self._processes.discard(process)
        result = CommandResult(
            stdout=b"".join(captured_stdout).decode("utf-8", errors="replace"),
            stderr=b"".join(captured_stderr).decode("utf-8", errors="replace"),
            returncode=process.returncode or 0,
        )
        if check and process.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise PluginError(
                "command_failed",
                f"命令执行失败：{Path(arguments[0]).name}",
                detail[-8192:] if detail else f"exit {process.returncode}",
            )
        return result

    @staticmethod
    def _terminate(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return

    @staticmethod
    def _kill(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return

    async def _stop_process(
        self,
        process: asyncio.subprocess.Process,
        *,
        grace_seconds: float = 1.0,
    ) -> None:
        self._terminate(process)
        try:
            await asyncio.wait_for(asyncio.shield(process.wait()), timeout=grace_seconds)
        except TimeoutError:
            self._kill(process)
            await process.wait()

    async def cancel_all(self, *, grace_seconds: float = 1.0) -> None:
        processes = list(self._processes)
        if processes:
            await asyncio.gather(
                *(self._stop_process(process, grace_seconds=grace_seconds) for process in processes),
                return_exceptions=True,
            )

    def terminate_all_now(self) -> None:
        """Signal owned commands without delaying Decky's unload callback."""

        for process in list(self._processes):
            self._terminate(process)
