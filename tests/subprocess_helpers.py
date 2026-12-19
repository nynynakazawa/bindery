"""Bounded stdio for subprocess tests on POSIX and Windows."""

import asyncio
from contextlib import asynccontextmanager, suppress


@asynccontextmanager
async def stdio_process(*args, env):
    # Leave stderr with pytest so diagnostics are captured even when stdout
    # stalls. An unread stderr pipe can fill and block the child.
    process = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, env=env,
    )
    try:
        yield process
    finally:
        process.stdin.close()
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await asyncio.wait_for(process.communicate(), timeout=10)
