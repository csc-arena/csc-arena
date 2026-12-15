import os
import selectors
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import ContextManager, Protocol

from .referee import Move

AUDIT_DIR = Path(os.environ.get("ARENA_AUDIT_DIR", "/home/ubuntu/repos/csw24-audit/scrabble-engine"))
WORD_LIST = Path(os.environ.get("ARENA_WORD_LIST", AUDIT_DIR / "build/csw24.txt"))
HISTORICAL_DIR = Path(os.environ.get("ARENA_HISTORICAL_DIR", AUDIT_DIR / "games/csw24"))
GREEDY_BINARY = Path(__file__).resolve().parents[1] / "build" / "greedy_engine"


class EngineAdapter(Protocol):
    def move(self, board: list[str], rack: str, bag_count: int, unseen: str) -> Move: ...


class Engine(Protocol):
    name: str

    def open(self) -> ContextManager[EngineAdapter]: ...


def parse_move(line):
    parts = line.split()
    if len(parts) in (5, 6):
        action, row, col, direction, tiles, *score = parts
        try:
            row, col = int(row), int(col)
            int(score[0] if score else "0")
            if action == "X":
                action = "E"
            if action == "P" and tiles == "-":
                return Move("P")
            if action == "E":
                return Move("E", tiles=tiles)
            if action == "M" and direction in ("H", "V") and 0 <= row < 15 and 0 <= col < 15:
                return Move("M", row, col, direction, tiles)
        except ValueError:
            pass
    raise RuntimeError(f"Invalid move response from engine: {line!r}")


class LineAdapter:
    def __init__(self, command, timeout=90):
        self.command, self.timeout = command, timeout
        self.pending = b""

    def __enter__(self):
        try:
            self.process = subprocess.Popen(
                (sys.executable, "-I", str(Path(__file__).with_name("engine_exec.py").resolve()), *self.command),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True,
                stderr=subprocess.DEVNULL, bufsize=0, cwd="/",
                env={"PATH": os.defpath, "LANG": "C"},
            )
        except OSError as exc:
            raise RuntimeError(f"Could not start engine: {exc.strerror}") from exc
        return self

    def __exit__(self, *_):
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        finally:
            self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()

    def move(self, board, rack, bag_count, unseen):
        request = f"{bag_count} {rack or '-'} {unseen or '-'}\n" + "\n".join(board) + "\n"
        deadline = time.monotonic() + self.timeout
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(self.process.stdin, selectors.EVENT_WRITE)
                if not selector.select(max(0, deadline - time.monotonic())):
                    raise RuntimeError("Engine timed out")
                self.process.stdin.write(request.encode("ascii"))
            response = self.read_line(deadline).decode("ascii")
        except (OSError, UnicodeError) as exc:
            raise RuntimeError("Engine protocol I/O failed") from exc
        return parse_move(response)

    def read_line(self, deadline):
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b"\n" not in self.pending:
                if len(self.pending) > 256:
                    raise RuntimeError("Engine response exceeded 256 bytes")
                left = deadline - time.monotonic()
                if left <= 0 or not selector.select(left):
                    raise RuntimeError("Engine timed out")
                chunk = os.read(self.process.stdout.fileno(), 256)
                if not chunk:
                    raise RuntimeError("Engine exited without a move")
                self.pending += chunk
        line, self.pending = self.pending.split(b"\n", 1)
        if len(line) > 256:
            raise RuntimeError("Engine response exceeded 256 bytes")
        return line


@dataclass(frozen=True)
class LineEngine:
    name: str
    command: tuple[str, ...]

    def open(self):
        return LineAdapter(self.command)


def csw_engine(name, binary, samples):
    return LineEngine(name, (str((AUDIT_DIR / "build" / binary).resolve()), str(WORD_LIST.resolve()), str(samples)))


BUILTINS = {
    "csw24-398a0bd-fast": csw_engine("CSC Fast", "engine-398a0bd", 0),
    "csw24-398a0bd-sim": csw_engine("CSC Standard", "engine-398a0bd", 8),
    "csw24-baseline": LineEngine("CSC Baseline", (str(GREEDY_BINARY), str(WORD_LIST.resolve()))),
    "csw24-398a0bd-deep": csw_engine("CSC Deep", "engine-398a0bd", 20),
}
