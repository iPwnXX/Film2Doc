# First run

[中文](START.md) · English · [Home](README.en.md)

You can give a final document directly to an AI. To watch Sprite Fright, extract `Film2Doc-Demo.zip` and open `Demo/index.html`. Install the tools below to create a record of your own.

## Set up this checkout

Download and unzip the project or clone it. Open the folder containing this file, `core`, `ear` and `pyproject.toml`. You can also ask Codex:

> Follow START.en.md and set up Film2Doc in a virtual environment in this folder. Check what's missing. Leave my system settings and videos alone and skip large model downloads.

Use macOS or Linux with Python 3.12+, FFmpeg and ffprobe. The preflight check looks for 5 GB of free space. A feature may use more. To do it yourself, run:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install .
python3 -m core.doctor --ai codex
```

The dot installs this checkout. Avoid similarly named online packages. First setup downloads build dependencies and PyYAML. In a new terminal, run `source .venv/bin/activate` again from this folder. If the Codex workspace is offline, install from your terminal and ask Codex to use the existing environment. Never paste secrets into chat. Install a compatible Python or FFmpeg first if missing. The check only reports what it sees.

If you already have all the build and runtime dependencies for this OS and Python version, use `python3 -m pip install --no-index --find-links ../wheels .` in the virtual environment with a wheels folder next to the project. For paths with spaces, pass the quoted path directly to `--find-links`. Setting `PIP_FIND_LINKS` to an absolute path with spaces can cause pip to split it and report that setuptools is missing. The ZIP omits these dependencies.

This setup stays in this checkout. If your client doesn't discover the [project skill](.agents/skills/film2doc/SKILL.md), ask it to read the file. No global configuration change is needed.

## Search Sprite Fright

The source includes the [full record](film2doc/sprite-fright.md) and a [local search page](guide/index.html). After download, choose English and Search all. Search “蜗牛” (snail) for the visual notes and “Snail” for the English dialogue. The notes contain spoilers. These commands make a new `work/demo/` with the record and player. No model required.

```bash
python3 -m film2doc demo --lang en
python3 -m film2doc find work/demo/final.md Snail --track speech
python3 -m film2doc find work/demo/final.md 录音机
```

Open `work/demo/index.html`. Reuse the page or choose a fresh directory with `--out`. There are 14 matches for 录音机 (recorder). Compare the cue at 06:46 and the credits at 09:27.

**Capture a frame.** Only the full demo includes the film. Put the current source folder inside `Demo`, then install and run from that folder. The movie is in the sibling `demo` folder. This saves `work/demo/snail.png` and the actual frame timestamp in `work/demo/snail.json`.

```bash
python3 -m film2doc frame --source ../demo/sprite-fright.mp4 --doc work/demo/final.md --id w0001-sp-0023 --at 18.5 --out work/demo/snail.png
```

If your matching copy lives elsewhere, choose it in the player and change `--source` to its path when capturing frames. You can also link the local video with `demo --video`. For an optional local video and audio encoding check, run `python3 -m film2doc demo --test-clip --out work/check` with libx264 and AAC support in FFmpeg.

## Use your own clip

Run `python3 -m film2doc config` to see the language and file location. The preference lives in `~/.config/film2doc/config.json` (or under `XDG_CONFIG_HOME`). The first command uses the terminal locale. In automatic mode the project skill saves the conversation language. To pin English across projects use `python3 -m film2doc config --lang en`. Use `en` for English, `zh` for Chinese and `auto` to reset. For one run only, add `--lang en` to the command. The preparation command below uses your current preference.

New archives always use English file and folder names. Draft notes and the final document follow the same language setting. New plans remember their language. Changing the preference leaves previous folders and documents intact. After loading the environment, use `$DOC` for the final path. For runs predating this setting, use the original path. Model notes follow the plan. Quoted dialogue and visible words stay in the source language. Existing samples keep their original notes. Some low-level diagnostics and reference material remain in Chinese.

Choose a short video you have permission to send to the selected AI service. Put it in the workspace, for example at `work/clip.mp4`. A neutral name avoids giving away the title. Specify the range. The commands below use the whole clip.

> Use Film2Doc to archive work/clip.mp4. First explain which service will receive the images and sound, likely time and usage, and missing tools. Once we agree on scope, watch and listen directly, seal the record and make the final document. Don't delegate to another model.

```bash
python3 -m film2doc prepare --source work/clip.mp4 --work work/film1
source work/film1/env.sh
python3 -m core.cli status --run "$RUN"
```

**No AI has watched the film yet.** These commands prepare files locally and check progress. Continue from the project root in a Codex conversation that can receive images and audio. Ask it to use the [project skill](.agents/skills/film2doc/SKILL.md), read the [watching guide](rules/viewing-guide.en.md) and the [general rules in Chinese](rules/viewing-rules.md), then start at the next pending window. Replace `source ./env.sh` in the manual recipe with `source work/film1/env.sh`. Don't repeat preparation.

- For an excerpt add `--start 0:01:15 --end 0:02:00` to `prepare`. Times refer to the original. Indexing still reads the whole file.
- Quick setup uses regular intervals. The model identifies cuts and listens without a transcript. Boundaries may split speech. If available, add `--cuts` for scene detection and `--asr` for local Whisper transcription. Both read the entire file again even for a short requested range. Check transcript clues against the audio. Set a target window length in seconds with `--window 30` when not using transcription.
- Codex handles both modalities by default. For other setups see the watching guide and choose `--ai gemini` or `--ai claude`. Keep progress and disclose any permission or input gaps. A text chat alone cannot hear audio.
- Pick a distinct `--work` per film or episode. This route creates separate archives. For comparisons, give a fresh conversation several documents and ask for episode-specific evidence. There is no automatic season index here.
- To resume, locate the task's original `env.sh` and use only the last two commands above. After closing checks and sealing, run `python3 -m core.cli final --run "$RUN"`. This regenerates the document. [Record corrections separately](rules/revisions.md).

### A 23-second trial

Why did the first window cover ten seconds when we added `--window 12` to `prepare`? This plan reserved two seconds for overlap and folded the short tail into the last window. Actual duration can differ from the target.

| Window | Responsible for | Media supplied | Times to enter |
|---|---|---|---|
| First | 0–10 s | 0–11 s | 0–11000 ms |
| Second | 10–23 s | 9–23 s | 0–14000 ms |

Each clip has its own clock starting at zero. In the second window, 1500 ms corresponds to 10.5 seconds in the film. Use film time for replay and frames. A shout sounded different across this boundary and both records survived. Search for “Unconfirmed overlap” and check the original before quoting or counting. If interrupted, load the existing environment and check progress. Leave the accepted window intact.

## What's in the folder?

| Under work/film1 | Purpose |
|---|---|
| `04_final/final.md` | Open this first. Give it to a new AI. The contents lead to segments, plot, people, open questions and evidence when available. |
| `01_draft/`, `02_observations/`, `03_seal/` | Original records, observations such as model submissions, and the checksum manifest. Keep sealed evidence intact. |
| `corrections.jsonl` | Appears for post-seal corrections. Keep with the original to rebuild the latest version. |
| `timeline.json`, `env.sh`, `media/` | Source fingerprint and clock, local paths, working media. Keep the workspace and source to resume or audit. Paths may need updating if you move. |

End sections may contain spoilers or gaps. For a cutoff, skip later notes and end sections. See [record format](rules/final-format.md).

Use the latest final document for each episode when comparing a series. While watching the next episode, previous context may omit corrections made after the earlier seal. The workflow command `recall` shows the first 15 and last 25 matches above 40 and up to 20 story results. The `find` command below lists every match in the four current tracks of one final document.

## Replay and extract

```bash
source work/film1/env.sh
python3 -m film2doc player "$DOC" --video "$SRC" --out "$WORK/review.html" --lang en
python3 -m film2doc find "$DOC" lighthouse raincoat --track visual
```

Open `review.html`. To open one record, append `#record=w0001-vi-0004` to the page address using the actual ID. This opens full search and seeks to the record. Press play to start. Omit `--video "$SRC"` to keep the file path out of the page and pick the source in the browser. Playback is local and depends on browser support. Try an H.264/AAC MP4 with the same timing if needed. HTML contains the record text and, if linked, a relative path. Review before sharing. Browser seeks are approximate. For a checked frame use the command below.

> I remember someone putting something back on a table. Try different words, adjacent dialogue and sounds. Compare candidate scenes, give original times and IDs, then extract a frame and explain why it captures the action.

`find` matches literal terms on the current four tracks. Any term matches by default. Use `--all` for all terms in one record. `--before 2:00` limits results to records that end within the first two minutes. Use `--json` for details. Ask your AI to translate a vague memory into clues, search synonyms in the document's languages and check the source. No match doesn't prove absence.

```bash
python3 -m film2doc frame --source "$SRC" --timeline "$TL" --doc "$DOC" --id RECORD_ID --out "$WORK/still.png"
```

Replace `RECORD_ID` with a real ID. The midpoint is the default. Add `--at 0:01:23.450` to choose another moment. Use a fresh output name per frame. For time alone omit the document and ID. The adjacent JSON includes source and image fingerprints, requested time and decoded frame time. Confirm the edition. Existing images and pages are not overwritten. With a record ID, `inside_record` checks the requested time. `decoded_start_inside_record` checks when that frame began. At a boundary a frame already on screen may have started earlier.

## Stop at my place

To keep later evidence out of a fresh conversation, make a local reading copy before handing over the record. For example, through minute eight:

```bash
python3 -m film2doc excerpt work/film1/04_final/final.md --before 8:00 --out work/so-far.md
```

Give the new chat only `work/so-far.md`. It excludes ongoing events, correction notes and end sections. It cannot detect a spoiler already written into the body.
