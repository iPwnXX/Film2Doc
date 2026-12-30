"""公共件：带错误码的异常、原子写文件、规范化 JSON 与哈希、ffmpeg/ffprobe 调用。"""
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


class HarnessError(RuntimeError):
    """code 供程序判断，detail 供人看。"""

    code = "HARNESS_ERROR"

    def __init__(self, detail, code=None, **data):
        self.code = code or self.code
        self.detail = detail
        self.data = data
        super().__init__(f"[{self.code}] {detail}")


class DriftError(HarnessError):
    code = "UNEXPLAINED_DRIFT"


class MapError(HarnessError):
    code = "SLICE_MAP_FAILED"


class ChannelLimitError(HarnessError):
    code = "CHANNEL_LIMIT"


class OfflineBlocked(HarnessError):
    code = "OFFLINE_BLOCKED"


class PlanError(HarnessError):
    code = "PLAN_INVALID"


class LedgerError(HarnessError):
    code = "LEDGER_INVALID"


def tool_python(name, module, *places) -> Path:
    """装了某个外部工具的 Python 在哪。先看环境变量，再看几个惯用位置，最后看当前这个 Python 自己有没有装。

    都没有时返回第一个惯用位置，由用它的地方报缺什么。
    """
    if os.environ.get(name):
        return Path(os.environ[name]).expanduser()
    return next((p for p in places if p.exists()), None) or (Path(sys.executable) if importlib.util.find_spec(module) else places[0])


def sealed(run) -> bool:
    """底稿封存了没有：旁边的目录里有它的校验清单。封存过的，任何命令都不许顺手往里写。
    清单里真列着这份底稿的计划或回执，而且列着的全部对得上才算；空的、乱码的、列着别的文件的、别的底稿的，都不算。"""
    run = Path(run).resolve()
    from .output import LAYOUTS
    for f in (p for item in LAYOUTS.values() for p in run.parent.glob("*/" + item.manifest)):
        rows = [x.split(maxsplit=1) for x in f.read_text(encoding="utf-8", errors="replace").splitlines()]
        want = {x[1].strip().removeprefix("*").removeprefix("./").removeprefix(run.name + "/"): x[0] for x in rows if len(x) == 2}
        mine = [n for n in want if n == "workplan.json" or n.startswith("receipts/")]
        if mine and all((run / n).is_file() and file_sha(run / n) == want[n] for n in mine):
            return True
    return False


def canonical(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha(path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


os.umask(_mask := os.umask(0))
MODE = 0o666 & ~_mask  # 临时文件默认只许自己读，换成平常新建文件的权限


@contextlib.contextmanager
def alone(path):
    """先读旧的、再整份写回的登记表，这一读一写要一口气做完。不排队的话，几条命令同时跑，后写的会把先写的那几行抹掉。

    进程退出或被杀，锁自动松开。锁文件留在旁边不删：删了反而会有两条命令各锁各的。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(f".{path.name}.lock"), "a") as k:
        fcntl.flock(k, fcntl.LOCK_EX)
        yield


def atomic_write(path, data) -> None:
    """同目录临时文件 → fsync → 改名 → fsync 目录。任何时刻被杀，目标文件要么是旧的完整版，要么是新的完整版。

    临时文件每次另起名字：几条命令同时写同一个文件时，共用一个名字会互相盖住，把半截内容换上去。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with open(fd, "wb") as f:
            os.fchmod(f.fileno(), MODE)
            f.write(data if isinstance(data, bytes) else data.encode())
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def dump_json(path, obj) -> None:
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def jsonl(rows) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def read_jsonl(path) -> list:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def add_rows(path, rows, keep=lambda r: True) -> None:
    """往登记表里添几行；keep 说旧的哪些行还留着。几条命令同时添，一行都不丢。"""
    path = Path(path)
    with alone(path):
        old = [r for r in read_jsonl(path) if keep(r)] if path.exists() else []
        atomic_write(path, jsonl([*old, *rows]))


def run(cmd) -> subprocess.CompletedProcess:
    """跑外部命令；失败时抛出带末尾日志的异常。文件路径从日志里抹掉，避免写进产物。"""
    cmd = [str(c) for c in cmd]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True)
    if r.returncode:
        tail = r.stderr.decode("utf-8", "replace")[-600:]
        for c in cmd:
            if "/" in c:
                tail = tail.replace(c, Path(c).name)
        raise HarnessError(f"{Path(cmd[0]).name} 退出码 {r.returncode}: {tail}", "TOOL_FAILED")
    return r


def ffmpeg(*args) -> subprocess.CompletedProcess:
    return run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *args])


def ffprobe_json(path, *args) -> dict:
    return json.loads(run(["ffprobe", "-v", "error", *args, "-of", "json", path]).stdout)
