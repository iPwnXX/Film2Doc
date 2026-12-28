"""切镜锚点：ffmpeg scdet 与 PySceneDetect 交叉核对，分成“必须逐条表态”和“仅供参考”两层。

分层依据是第二波真片实测：scdet 或 Adaptive 命中的几乎都是真切镜，进强制清单；
只有 Histogram 命中的多为挥手、遮挡、摇镜，降为弱提示。leap（和前后几帧比，忽然不像了，见 picture.py）
补暗处漏掉的切镜；暗片里多半是真的，亮片里多半不是，也只当弱提示。检测结果只是候选，不能当切镜答案。
PySceneDetect 装在独立环境里，用子进程调用，只回传帧号；毫秒一律由时间表换算，避免漏掉片源画面的起始偏移。
"""
import json
import subprocess
from pathlib import Path

from . import loudness, picture
from .common import HarnessError, dump_json, tool_python
from .contact_sheet import frame_times
from .timeline import scan_cuts

SCENE_PY = tool_python("OAA_SCENE_PY", "scenedetect", Path.home() / ".venvs/scenedetect/bin/python")
SCDET_MIN = 10.0
SAME_CUT_MS = 85  # 约 2 帧：不同检测器报的同一刀
SAME_LEAP_MS = 125  # leap 取变化最大的那一帧，和别的检测器能差到 3 帧
ORDER = ("scdet", "adaptive", "histogram", "leap")  # 同一刀取谁的时间

# 参数用库默认值：第二波 A 组把 Histogram 调得更敏感，同一片子的多报从 6 处涨到 25 处，真切镜没有多找到一处
_SCAN = """
import json, sys
import scenedetect
from scenedetect import SceneManager, open_video
from scenedetect.detectors import AdaptiveDetector, HistogramDetector
hits, m = {}, SceneManager()
for name, d in (("adaptive", AdaptiveDetector()), ("histogram", HistogramDetector())):
    hits[name] = []
    def step(t, img, fn=d.process_frame, out=hits[name]):
        r = fn(t, img)
        out.extend(int(x.get_frames()) if hasattr(x, "get_frames") else int(x) for x in r)
        return r
    d.process_frame = step
    m.add_detector(d)
m.detect_scenes(video=open_video(sys.argv[1]))
print(json.dumps(dict(version=scenedetect.__version__, hits=hits)))
"""


def scan_scenes(path, python=SCENE_PY) -> dict:
    """两个算法共用一遍解码，返回版本号与各自命中的帧号（从 0 起）。"""
    if not Path(python).exists():
        raise HarnessError("没有 PySceneDetect 环境；请用 --python 或环境变量 OAA_SCENE_PY 指定装有 scenedetect 的解释器。先不装也能看：跳过这一步，plan 去掉 --cuts 和 --anchors", "SCENEDETECT_MISSING")
    r = subprocess.run([str(python), "-c", _SCAN, str(path)], stdin=subprocess.DEVNULL, capture_output=True)
    if r.returncode:
        raise HarnessError("PySceneDetect 失败：" + r.stderr.decode("utf-8", "replace")[-400:].replace(str(path), Path(path).name), "SCENEDETECT_FAILED")
    return json.loads(r.stdout.decode().splitlines()[-1])


def combine(hits: dict[str, list[dict]]) -> tuple[list[dict], list[dict]]:
    """hits 是各检测器的 [{ms, score?}]。返回（强制锚点, 弱提示）。"""
    cuts = []
    for name in ORDER:  # 先放时间最可信的，后来的挂到最近的一刀上
        for h in hits.get(name, []):
            near = min(cuts, key=lambda c: abs(c["ms"] - h["ms"]), default=None)
            if near and abs(near["ms"] - h["ms"]) <= (SAME_LEAP_MS if name == "leap" else SAME_CUT_MS):
                near["detectors"] = [*near["detectors"], *([] if name in near["detectors"] else [name])]
            else:
                cuts.append(dict(ms=h["ms"], kind="cut", detectors=[name], **({"score": h["score"]} if "score" in h else {})))
    cuts.sort(key=lambda c: c["ms"])
    weak = lambda c: not {"scdet", "adaptive"} & set(c["detectors"])
    return ([dict(anchor_id=f"c{i:04d}", **c) for i, c in enumerate((c for c in cuts if not weak(c)), 1)], [c for c in cuts if weak(c)])


def run(src, tl: dict, out=None, python=SCENE_PY) -> dict:
    times, _ = frame_times(tl, src)
    scan = scan_scenes(src, python)
    hits = dict(scdet=scan_cuts(src, SCDET_MIN))
    for name, frames in scan["hits"].items():
        if any(not 0 <= f < len(times) for f in frames):
            raise HarnessError(f"{name} 的帧号超出时间表 0..{len(times) - 1}", "FRAME_RANGE")
        hits[name] = [dict(ms=round(times[f])) for f in frames]
    try:
        more = picture.measure(src, tl, times, python)
    except HarnessError as e:  # 这几样只是提示，量不成不耽误切点
        more = dict(picture_error=str(e))
    hits["leap"] = [dict(ms=t) for t in more.pop("leaps", ())]
    anchors, hints = combine(hits)
    try:
        more["sound_drops"] = loudness.drops(src, tl, python)
    except HarnessError as e:
        more["sound_error"] = str(e)
    r = dict(schema="oaa-cut-anchors/0.1", source_id=tl["source_id"], source_sha256=tl["sha256"], scenedetect=scan["version"],
             counts={k: len(v) for k, v in hits.items()}, anchors=anchors, hints=hints, **more)
    if out:
        dump_json(out, r)
    return r
