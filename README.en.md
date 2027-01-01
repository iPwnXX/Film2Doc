# <picture><source media="(max-width: 700px)" srcset="assets/film2doc-mobile.webp"><img src="assets/film2doc.webp" alt="Film2Doc" width="100%"></picture>

<p align="center" class="cover-tagline" lang="en"><strong>Turn films and series into timestamped documents. Multimodal models log shots, visuals, dialogue, and sound for offline search, frame lookup, and AI analysis.</strong></p>

<p align="center" class="cover-links">
  <a href="#features"><strong>Features</strong></a> · <a href="film2doc/sprite-fright.md">Archive</a> · <a href="#workflow">Workflow</a> · <a href="#quick-start">Start</a> · <a href="https://github.com/iPwnXX/Film2Doc#readme">简体中文</a>
</p>

<p align="center" class="demo-preview">
  <a href="https://ipwnxx.github.io/Film2Doc/index.html?lang=en"><picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="assets/player-en.jpg">
    <img src="assets/four-tracks-en.webp" alt="Four tracks of notes scroll in sync with a scene from Sprite Fright." width="100%">
  </picture></a><br>
  <b>2:12 preview</b>　·　<a href="https://ipwnxx.github.io/Film2Doc/archive.html?lang=en">Full film · 10:30 · 716 entries</a>
</p>

<p class="demo-caption">This clip is from <strong>Sprite Fright</strong>, an openly licensed short by Blender Studio. Film2Doc’s four tracks of notes stay in sync with the video during offline playback.<br>
  The 10½-minute film yielded 218 shots, 276 visual notes, 110 dialogue entries and 112 sound entries.</p>

<p class="demo-more"><a href="https://ipwnxx.github.io/Film2Doc/cases.html?lang=en">Explore field tests across films and series&nbsp;→</a></p>

## Features

- **Archive films and series.** Turn footage and audio into timestamped Markdown with a multimodal model.
- **Search offline.** Look up a line, action, sound or on-screen text to find its timecode.
- **Replay and capture frames.** Load the matching video to grab a still or check when a sound starts.
- **Analyze across episodes.** Use AI to trace relationships, props and callbacks by episode and timecode.

## Workflow

By the final scene, clues from the opening may have fallen outside the model’s context window. Film2Doc works through the film in order. Each segment starts with a brief covering the story so far, the characters and any open questions.

<p align="center">
  <a href="assets/workflow-en.svg"><picture>
    <source media="(prefers-color-scheme: dark) and (max-width: 700px)" srcset="assets/workflow-en-mobile.svg">
    <source media="(max-width: 700px)" srcset="assets/workflow-en-mobile-light.svg">
    <source media="(prefers-color-scheme: dark)" srcset="assets/workflow-en.svg">
    <img src="assets/workflow-en-light.svg" alt="Film2Doc splits the film locally, checks each segment, carries the story forward, then preserves and reviews the draft to produce a searchable document.">
  </picture></a>
</p>

1. **Prepare the footage locally.** Offline tools check for gaps in the audio and video timelines, then split the film and save each segment’s start and end times so you can trace entries back to the source. Optional cut detection and speech transcription flag possible edits and lines of dialogue for the model to verify.
2. **Apply the same rules to every segment.** The model reads the brief, watches and listens, then timestamps shots, visuals, dialogue and sounds. The software checks timecodes and required fields, returning incomplete entries for correction. Once a segment passes, Film2Doc saves the notes and updates the brief for the next one.
3. **Revisit open questions after the final scene.** Suppose we hear a caller in the opening scene but only learn their identity at the end. Record the identity at the reveal. If a replay shows that a line was misheard in the opening, correct it. After the draft is locked, independent reviewers log corrections separately. Film2Doc applies them to the final document and preserves the original draft.

### Agent options

At least one model needs the original audio to pick up tone, off-screen voices and ambient sounds. [View test results](TESTED.en.md)

| Model setup | Notes |
| --- | --- |
| **Gemini** in Antigravity | **Gemini natively understands both images and sound.** You can give Gemini a video clip with its soundtrack even without Film2Doc. For longer films, Film2Doc cuts the clips and [Antigravity’s built-in reader samples the frames](https://ipwnxx.github.io/Film2Doc/codex-harness.html?lang=en#gemini). |
| **GPT-6.3 Astra** | **Astra also understands images and sound together.** There are two ways to use it.<br>**1. [Responses API](https://ipwnxx.github.io/Film2Doc/codex-harness.html?lang=en#api)**　As with Gemini, you can submit a video clip with sound directly and ask Astra to analyze both together. API usage is billed separately.<br>**2. Codex Harness**　[Our tests to date](https://ipwnxx.github.io/Film2Doc/codex-harness.html?lang=en#codex) and [community reports](https://ipwnxx.github.io/Film2Doc/codex-harness.html?lang=en#issues) suggest that the Codex harness may restrict Astra’s native video input. Astra can still listen to the original audio directly. Film2Doc therefore builds frame grids locally and sends the grids and audio to Astra separately for analysis. |
| **Claude Opus 5.6** in Claude Code<br>with Codex or Gemini | **This generation of Claude can see images but does not accept audio input.** Codex or Gemini listens to the soundtrack. **Claude leads the analysis and makes the final decisions.** It matches the audio notes to the footage by timecode, uses the surrounding scenes to work out who is speaking and what happened, and decides what to record. |

## Quick start

Download the [full demo v0.1.0](https://github.com/iPwnXX/Film2Doc/releases/latest/download/Film2Doc-Demo.zip) · [Current source ZIP](https://github.com/iPwnXX/Film2Doc/archive/refs/heads/main.zip)

<kbd>macOS / Linux</kbd> · <kbd>Python 3.12+</kbd> · <kbd>FFmpeg + ffprobe</kbd>

For language settings, extract the current source ZIP linked above. The demo contains an older copy. Open the folder containing this README in Codex. The [Film2Doc skill](.agents/skills/film2doc/SKILL.md) is included.

> Follow START.en.md to install Film2Doc in this project and check its dependencies. Open the Sprite Fright example and find the girl greeting the snail. If the film is available, capture a frame of her crouching down with its source details. Leave my videos untouched.

<details>
<summary><strong>Install and search in a terminal</strong></summary>

Run from the repository root. Installation usually needs an internet connection for dependencies. Reading the bundled record uses no model.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install .
python3 -m core.doctor --ai codex
python3 -m film2doc demo --lang en
python3 -m film2doc find work/demo/final.md Snail --track speech
```

Open `work/demo/index.html`. If you have the full demo, extract the current source ZIP inside `Demo` so the command finds the film automatically. You can also choose a matching local video in the player. [Frame capture and other commands](START.en.md)

</details>

### Archive your own video

New archives always use English file and folder names. Draft notes and the final document follow the same language setting. The project skill detects your conversation language. Save English across projects with `python3 -m film2doc config --lang en`. Replace `en` with `zh` for Chinese or `auto` to resume detection. This affects new archives. Dialogue and on-screen text keep their original wording.

Choose a short clip you have permission to share with your AI provider. Save it as `work/clip.mp4`. Processing sends images and audio to the selected service and counts against your usage allowance. Here’s a sample request for Codex.

> Use Film2Doc to archive work/clip.mp4. Tell me where the images and audio will go and estimate the time and usage if possible. Wait for me to confirm the scope. Then watch the clip, check and seal the source notes, and generate the final document. Tell me where it is and flag anything uncertain.

The [guide](START.en.md) saves your first record at `work/film1/04_final/final.md` (final document). Sealing checks file completeness and preserves the original notes. You can apply corrections separately and rebuild the document. Keep the video and workspace for replay and frame capture.

## Working with a record

A new conversation can read the Markdown on its own. The closing sections include a synopsis and character notes. For a series, archive episodes separately and read the records together.

| Task | Example request |
| --- | --- |
| Find a scene | Someone typed a line and erased it. What was on screen? Who was talking around that time? |
| Trace a relationship | When do viewers learn they’re siblings? Separate the early hints from the confirmation. Include episodes and timestamps. |
| Avoid spoilers | I’m eight minutes in. Export just the excerpt up to that point for a new conversation to read on its own. |
| Check a detail | Capture the frames before and after the text disappears. Include record IDs and actual frame times. |
| Replay in sync | Build a local player from this video and its final record so I can read along. |

Search matches text and record IDs. An AI can suggest clues and synonyms from a vague recollection. Closing notes, revisions and full search may reveal spoilers.

## Model limitations and disclaimer

- **Transcription accuracy**　In our tests, Codex sometimes summarized song lyrics or sensitive dialogue. Film2Doc also records only the gist of lyrics by design. Models may miss or mishear dialogue, ambient sounds or sound effects. They may also attribute lines to the wrong speaker. Before quoting dialogue, use the timestamp to check the original audio.
- **Media rights**　Use only films and recordings you can lawfully access. Before sending clips to a third party or publishing frames, dialogue, audio or video, confirm that you have permission or another legal basis for that use. Film2Doc’s open-source license grants no rights to the underlying media.
- **Data and privacy**　You can search existing records offline. When you use online models to create a record, the services involved receive images or audio. For example, the bundled Claude workflow sends images to Claude and audio to Codex. Before submitting material, check your account settings and the terms for each service. See [OpenAI data controls](https://help.openai.com/en/articles/7730893-data-controls-in-chatgpt), [Google Antigravity terms](https://antigravity.google/terms/) and [Claude privacy settings](https://privacy.claude.com/en/articles/12109829-how-do-i-change-my-model-improvement-privacy-settings).
- **Identity and attribution**　Use character notes to study roles and relationships on screen. Do not use Film2Doc to identify people or infer their real-world identities. When sharing results, label AI-generated material and distinguish direct quotes from interpretation and uncertain details.

## Documentation and license

[Workflow and examples](https://ipwnxx.github.io/Film2Doc/workflow.html?lang=en) · [Recording workflow](rules/viewing-guide.en.md) · [Field tests and limitations](TESTED.en.md) · [First-run feedback](FEEDBACK.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)

[Sprite Fright (2021)](https://studio.blender.org/projects/sprite-fright/pages/about/) © Blender Foundation | [studio.blender.org](https://studio.blender.org/), licensed under [CC BY 1.0](https://creativecommons.org/licenses/by/1.0/). The demo ZIP retains the full film. The README excerpt (00:13.625–02:25.625) adds a four-track timeline. The film, stills, soundtrack, transcribed dialogue and film imagery in screenshots retain this license. Film2Doc added timestamps, notes and revisions. Film2Doc is not affiliated with or endorsed by Blender.

Project code and documentation are licensed under [Apache-2.0](LICENSE). Run the test suite from the repository root.

```bash
python3 -m unittest discover -s tests -t .
```

<sub>Contact · X <a href="https://x.com/IpwnTw84781">@IpwnTw84781</a></sub>
