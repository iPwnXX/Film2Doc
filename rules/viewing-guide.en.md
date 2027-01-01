# Watching guide

[中文](viewing-guide.md) | English

For the AI that watches and the person who sets it up. The steps are the same for every setup. Only the section "How to watch and listen" differs.

Preparation runs locally without sending the film to the online viewing service. Optional transcription and voice comparison use local models. It cuts the film into pieces (each is called a window), hands out one task card per window, checks the answers and merges them into one record. Understanding the film is the AI's job.

## Choose a setup first

| Who watches | Who listens | `CHANNEL` in the plan |
|---|---|---|
| Astra 6.3 in Codex | Itself | `flash-audio` |
| Gemini in Antigravity | Itself | `gemini-antigravity` |
| Claude | One of the two above, called separately. Only the program that calls Codex is ready | `flash-audio` |

The channel names are old names we kept. They only decide how the film is cut: `flash-audio` cuts one sound file per window, with the picture taken as contact sheets; `gemini-antigravity` cuts one small video with sound per window.

> If you used `prepare` in [First run](../START.en.md), skip to section 2. Replace `source ./env.sh` throughout with the path for this run, e.g. `source work/film1/env.sh`. Omit `--hints "$CUTS"` on the card if you don't have cut hints. Section 1 is an alternative manual route.

## 1. Preparation, done by a person in their own terminal

Finding cuts and transcribing use tools installed elsewhere, which the AI's sandbox may not be able to run, so do this first. Run everything from the root of this repository.

Check what is missing. Replace `codex` with what you use: `codex`, `gemini` or `claude`.

```bash
python3 -m core.doctor --ai codex
```

Create an `env.sh` in the repository root. Every later command uses it to find files. A film title can remind the AI of the plot, so give the source file a name that does not reveal the film.

```bash
source .venv/bin/activate
export WORK="$PWD/work/film1"
export SRC="$PWD/work/clip.mp4"
export TL="$WORK/timeline.json" CUTS="$WORK/cut_anchors.json" TOOLS="$WORK/tools"
export RUN="$WORK/01_draft" OBS="$WORK/02_observations" SEAL="$WORK/03_seal" MEDIA="$WORK/media"
mkdir -p "$TOOLS" "$RUN" "$OBS" "$MEDIA"
```

Put a copy at `work/clip.mp4` or set `SRC` to the actual path, then run these in order. The `plan` line is written for Codex watching and listening itself. For other setups, see the notes below:

```bash
source ./env.sh
python3 -m core.cli probe --source "$SRC" --id S01 --out "$TL"
python3 -m core.cli cutanchors --source "$SRC" --timeline "$TL" --out "$CUTS"
python3 -m core.cli asr --source "$SRC" --out "$TOOLS/whisper.json"
python3 -m core.cli plan --source "$SRC" --timeline "$TL" --cuts "$CUTS" --anchors "$CUTS" --speech "$TOOLS/whisper.json" --channel flash-audio --direct --output-language en --run "$RUN"
python3 -m core.cli cut --source "$SRC" --timeline "$TL" --run "$RUN" --media "$MEDIA"
```

- **Codex watches and listens itself:** use it as it is. Do not leave out `--direct`: with it, every sheet and every stretch of sound has to be reported as received before an answer is accepted. Without it, nothing can be sent, and you have to plan again in a new folder.
- **Gemini:** replace `--channel flash-audio --direct` with `--channel gemini-antigravity`.
- **Claude watches, another listens:** remove `--direct`.

**Without PySceneDetect, `cutanchors` stops with an error.** To go on without it, do not run `cutanchors`, and remove `--cuts "$CUTS" --anchors "$CUTS"` from `plan`. Everything else stays the same. There are then no hints about cuts: the AI has to find them in the picture itself, the record says this step was not run, and cuts are more likely to be missed.

**Without Whisper**, skip `asr` and remove `--speech "$TOOLS/whisper.json"` from `plan`. A window may then end in the middle of a sentence. You still need to hear the audio. If both tools are missing, apply both omissions.

To watch only a part, add `--start-ms` and `--end-ms` to `plan`, both in milliseconds.

## 2. Hand it to the AI

Open the AI you use in the root of this repository, with its default permissions. Do not loosen them for this. Give it this text:

> Read `rules/viewing-guide.en.md` and `rules/viewing-rules.md` in full. Using the setup "X watches, Y listens", start from the next window reported by `status`, watch window by window to the end, and seal the record. Run `source ./env.sh` before every command. Whether a tool is installed is decided by `python3 -m core.doctor`. Do not look up anything about the film.

The shared rules are written in Chinese. Follow the output language in the task card. Write original notes, uncertainties, character descriptions and summaries in that language. Preserve original dialogue and visible text. For new plans in either language, use character_profiles.json and recap.md inside the observations folder when requested.

## 3. Watch window by window, done by the AI

Start at `w0001`. Move on only after a window has been accepted:

1. Get the task card and read all of it: `python3 -m core.cli card --run "$RUN" --win w0001 --hints "$CUTS"`
2. Watch and listen to this window, as described in the next section. Note what you heard before you look at the transcript.
3. Get the transcript: `python3 -m core.cli clues --run "$RUN" --win w0001 --tools "$TOOLS"`. It makes mistakes, so the original sound decides.
4. Write the answer following `fields` on the card and save it as `$OBS/w0001.answer.json`. All times are milliseconds within this window.
5. Hand it in: `python3 -m core.cli submit --run "$RUN" --file "$OBS/w0001.answer.json"`. If it is returned, fix what the message says and hand it in again.

You can stop and resume. `python3 -m core.cli status --run "$RUN"` tells you which window is next. If the conversation was compacted, read the rules again before going on.

**Do not write what the audience does not know yet into earlier text.** An identity or reason revealed later belongs in the window where it is revealed. Use `fixes` only when you really saw or heard something wrong earlier.

## 4. How to watch and listen

This is the only part that differs between setups.

**Codex watches and listens itself**
- Get the contact sheets first: `python3 -m core.cli cutsheet --source "$SRC" --timeline "$TL" --run "$RUN" --win w0001 --out "$MEDIA/sheets"`
- Then follow [receiving the original sound directly](../ear/direct-audio.md) (in Chinese) to bring sheets and sound into the conversation, including lip sheets and close-ups. A sheet can get lost on the way, so after every send use `received` to report what you really saw and heard, and send the missing ones again. The answer is accepted only when nothing is missing.

**Gemini watches and listens itself**
- The card gives `file` and `VideoOptions`. Open that file under `$MEDIA/` with the file reading tool `read_file` and copy `VideoOptions` as it is. Picture and sound arrive together.
- For a closer look, add `--zoom START END` to the card command and read again using the new card.
- Write and hand in the answer right after each window. In a long conversation, earlier video is dropped.
- In `reads`, put the frame count you actually received and whether you heard sound. The program cannot check this for you.
- If the film has a high bitrate, `plan` stops with the message “超出渠道约束” (over the channel's limits). Make a smaller copy in the terminal, point `SRC` in `env.sh` to it, choose a new `WORK`, and start the preparation again:

  ```bash
  ffmpeg -i source.mp4 -map 0:v:0 -map 0:a:0 -vf "scale=-2:'min(1080,ih)'" -c:v libx264 -crf 23 -maxrate 1500k -bufsize 3000k -pix_fmt yuv420p -c:a aac -b:a 128k work/clip.mp4
  ```

**Claude watches, Codex listens**
- Contact sheets work as in the Codex setup.
- Claude cannot hear, so every window has to be sent to Codex: `python3 ear/listen.py --run "$RUN" --win w0001 --start 0 --end LENGTH --obs "$OBS" --why "whole window, first pass"`. LENGTH is the second number of `local_ms` on the card.
- Codex only hears the sound. Claude decides from the picture who is speaking and what goes into the record. Anything that was not sent for listening must not be marked `heard`.
- Read the section “自己听不了声音时” (when you cannot hear) in the general rules.

## 5. Finishing

When all windows are in, follow “收工和封存” (finishing and sealing) in the general rules: compare voices, match faces, go through open questions, rewrite the summary, run the final check, seal.

Let the installation check decide whether the voice comparison tool is there; not finding it in the default Python does not mean it is missing. Only if the check says it is missing, state that this step was skipped: `python3 -m core.cli cast --run "$RUN" --skip "pyannote not installed, voices not compared"`.

A sealed record is not changed any more. Next, build the final version, the one text to search and check from then on. It is saved as `$WORK/04_final/final.md`:

```bash
python3 -m core.cli final --run "$RUN"
```

Mistakes found later are written as separate revisions, as described in [how to write a revision](revisions.md) (in Chinese). Then run the command above again. Do not edit the final version directly: rebuilding overwrites it. For what each field means, see the [format of the final version](final-format.md) (in Chinese).

## Parts of the general rules you can ignore

- Small scripts such as `$KIT`, `window.py` and `listen_hints.py` are not included here. Use the commands above instead.
- “由外面的程序代做” (done by an outside program) and “提前送听” (sent for listening ahead of time) do not apply here. You do every step yourself.
