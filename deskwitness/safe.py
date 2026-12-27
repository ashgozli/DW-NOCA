"""What comes from the agent, its sandbox or its VM is not trusted: JSON a browser always accepts, and a limit on how much a command may send."""
import json
import math
import os
import subprocess
import threading
from pathlib import Path

ERROR_BYTES = 64 << 10


def number(text: str) -> float | str:
    """Python reads 1e999 as infinity, and a browser refuses infinity. Such a number stays the text it was."""
    value = float(text)
    return value if math.isfinite(value) else text


def loads(text: str | bytes) -> object:
    """Like json.loads, but NaN and Infinity arrive as text."""
    return json.loads(text, parse_constant=str, parse_float=number)


def tidy(value: object) -> object:
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if value != value else "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        return {str(k): tidy(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [tidy(v) for v in value]
    return value


def dumps(value: object, **options: object) -> str:
    """JSON that every browser reads: a number that is not finite is written as text."""
    try:
        return json.dumps(value, allow_nan=False, **options)
    except ValueError:
        return json.dumps(tidy(value), allow_nan=False, **options)


def folder(path: Path) -> None:
    """Make a folder, and the missing ones above it, each of them readable only by this person."""
    for missing in reversed([p for p in (path, *path.parents) if not p.exists()]):
        missing.mkdir(mode=0o700, exist_ok=True)


def keep(path: Path, data: bytes) -> None:
    """Write a file that only this person can read, from its first moment on, and never half written."""
    folder(path.parent)
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(data)
    new.replace(path)


class TooMuch(RuntimeError):
    """A command sent more than it may."""


def run(command: list[str], limit: int, timeout: float, env: dict[str, str] | None = None) -> tuple[int, bytes, bytes]:
    """Run a command and return its exit code, output and last error text. It is stopped when its output passes `limit`."""
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as process:
        out, err, over = bytearray(), bytearray(), threading.Event()

        def read_out() -> None:
            while chunk := process.stdout.read1(1 << 16):
                out.extend(chunk)
                if len(out) > limit:
                    over.set()
                    process.kill()
                    return

        def read_err() -> None:
            while chunk := process.stderr.read1(1 << 16):
                err.extend(chunk)
                del err[:-ERROR_BYTES]

        readers = [threading.Thread(target=work, daemon=True) for work in (read_out, read_err)]
        for reader in readers:
            reader.start()
        try:
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
        finally:
            for reader in readers:
                reader.join(5)
        if over.is_set():
            raise TooMuch(f"It sent more than {limit >> 20 or 1} MB, so it was stopped.")
        return process.returncode, bytes(out), bytes(err)
