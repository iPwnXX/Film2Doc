"""按音色分出谁在说话（pyannote）。平时默认不跑全片；看片时分不清是谁的声音，再对那一小段临时跑。

整套模型要占近 6 GB 内存，所以本机同一时间只跑一个，后来的排队等。只在本机算，断网跑，不下载权重。
"""
import contextlib
import fcntl
import json
import os
import subprocess
import tempfile
from pathlib import Path

from .cast import VOICE_MODEL, VOICE_PY
from .common import HarnessError

MODEL = VOICE_MODEL.removeprefix("models--").replace("--", "/")
LOCK = Path("/tmp") / f"oaa-pyannote-{os.getuid()}.lock"  # 不放工程里：每个隔离工作区都要认同一把锁
_SPLIT = """
import json, sys, wave, numpy as np, torch
from pyannote.audio import Pipeline
with wave.open(sys.argv[1]) as w:
    r, x = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), "<i2").astype("float32")[:, None] / 32768
p = Pipeline.from_pretrained(sys.argv[2])
dev = "mps" if torch.backends.mps.is_available() else "cpu"
p.to(torch.device(dev))
o = p({"waveform": torch.from_numpy(x.T.copy()), "sample_rate": r})
o = getattr(o, "speaker_diarization", o)
t = [dict(speaker=s, start_ms=round(g.start * 1000), end_ms=round(g.end * 1000)) for g, _, s in o.itertracks(yield_label=True)]
print(json.dumps(dict(model=sys.argv[2], device=dev, turn_count=len(t), speakers=sorted({y["speaker"] for y in t}), turns=t)))
"""


@contextlib.contextmanager
def alone(lock=None):
    """同一时间只放一个进来；程序退出或被杀，锁自动松开。"""
    fd = os.open(lock or LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def split(wav, python=VOICE_PY) -> dict:
    """对一段 16 kHz 单声道 WAV 分人，时间从这段声音的开头算起。"""
    if not Path(python).exists():
        raise HarnessError("找不到 pyannote 环境", "VOICE_ENV_MISSING")
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()} | dict(HF_HUB_OFFLINE="1")  # 断网跑，代理设置反而会报错
    with alone(), tempfile.TemporaryDirectory(prefix="voices-") as d:
        r = subprocess.run([str(python), "-I", "-c", _SPLIT, str(Path(wav).resolve()), MODEL], cwd=d, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if r.returncode:
        raise HarnessError("分人失败：" + r.stderr[-400:].replace(str(Path.home()), "~"), "VOICE_FAILED")
    return json.loads(r.stdout.splitlines()[-1])
