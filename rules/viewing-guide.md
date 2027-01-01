# 看片做法

中文 | [English](viewing-guide.en.md)

给看片的 AI 和装它的人。步骤对几种搭配都一样，不同的地方只在“怎么看、怎么听”那一节。

备料在本机完成，不向在线看片服务发送影片。按需启用的转写、声音比对等工具会用本机模型。它把片子切成一段一段（叫一窗），逐窗发任务卡，检查交上来的答卷，合成底稿。看懂片子是 AI 的事。

## 先选搭配

| 谁看画面 | 谁听声音 | 计划里的 `渠道名` |
|---|---|---|
| Codex 里的 Astra 6.3 | 它自己 | `flash-audio` |
| Antigravity 里的 Gemini | 它自己 | `gemini-antigravity` |
| Claude | 另外调用上面两家之一。现在只备好了调用 Codex 的程序 | `flash-audio` |

渠道名是沿用下来的老名字，只决定片子怎么切：`flash-audio` 每窗切一个声音文件，画面另取拼图；`gemini-antigravity` 每窗切一个带声音的小视频。

> 已按[新手指南](../START.md)用 `prepare` 备好片的，直接从第二节开始。把各处的 `source ./env.sh` 换为该任务实际路径，例如 `source work/film1/env.sh`。没有切镜清单时出卡省去 `--hints "$CUTS"`。第一节是手动备料的替代步骤。

## 一、备料，人在自己的终端里做

找换镜头和转写要用装在别处的工具，AI 的沙箱里可能用不了，所以先做好。都在本仓库根目录运行。

先查缺什么，`codex` 换成你用的：`codex`、`gemini` 或 `claude`。

```bash
python3 -m core.doctor --ai codex
```

在仓库根目录建一个 `env.sh`，后面每条命令都靠它找到文件。片名会让 AI 想起剧情，片源请用看不出片名的文件名。

```bash
source .venv/bin/activate
export WORK="$PWD/work/film1"
export SRC="$PWD/work/clip.mp4"
export TL="$WORK/timeline.json" CUTS="$WORK/cut_anchors.json" TOOLS="$WORK/tools"
export RUN="$WORK/01_draft" OBS="$WORK/02_observations" SEAL="$WORK/03_seal" MEDIA="$WORK/media"
mkdir -p "$TOOLS" "$RUN" "$OBS" "$MEDIA"
```

把片源副本放到 `work/clip.mp4`，或把 `SRC` 改成文件的实际路径，然后依次运行。`plan` 那条写的是 Codex 自己看、自己听，换别的搭配看下面的说明：

```bash
source ./env.sh
python3 -m core.cli probe --source "$SRC" --id S01 --out "$TL"
python3 -m core.cli cutanchors --source "$SRC" --timeline "$TL" --out "$CUTS"
python3 -m core.cli asr --source "$SRC" --out "$TOOLS/whisper.json"
python3 -m core.cli plan --source "$SRC" --timeline "$TL" --cuts "$CUTS" --anchors "$CUTS" --speech "$TOOLS/whisper.json" --channel flash-audio --direct --output-language zh --run "$RUN"
python3 -m core.cli cut --source "$SRC" --timeline "$TL" --run "$RUN" --media "$MEDIA"
```

- **Codex 自己看、自己听：** 照抄。`--direct` 不能漏：有了它，每张图、每截声音都要回报收到了，才能交卷。漏写了送不出图和声音，要换个目录重新建计划。
- **Gemini：** 把 `--channel flash-audio --direct` 换成 `--channel gemini-antigravity`。
- **Claude 看，别家听：** 去掉 `--direct`。

**没装 PySceneDetect，`cutanchors` 会报错停下。** 想先不装也能看：不运行 `cutanchors`，再从 `plan` 里去掉 `--cuts "$CUTS" --anchors "$CUTS"`，别的照旧。这样没有换镜头的提示，由看片的 AI 自己从画面里找，底稿里会写明这一步没跑，漏掉切换的可能更大。

**还没装 Whisper**，可以先走一遍不带转写的流程。跳过 `asr`，从 `plan` 去掉 `--speech "$TOOLS/whisper.json"`。窗口可能切在半句话中间，仍需听原声。切镜和转写都没装时，两处都按上面的说明省去。

只看一段，给 `plan` 加 `--start-ms` 和 `--end-ms`，都是毫秒。

## 二、交给 AI

在本仓库根目录打开你用的 AI，用它的默认权限，不要为了看片放开权限。把这段话给它：

> 完整读 `rules/viewing-guide.md` 和 `rules/viewing-rules.md`，按“某某看、某某听”这种搭配，从 `status` 说的下一窗开始，一窗一窗看完并封存。每条命令前先 `source ./env.sh`。工具装没装，以 `python3 -m core.doctor` 为准。不查片子的任何外部资料。

## 三、逐窗看，AI 做

从 `w0001` 开始，一窗收下了再看下一窗：

1. 出任务卡，完整读一遍：`python3 -m core.cli card --run "$RUN" --win w0001 --hints "$CUTS"`
2. 看这一窗、听这一窗，做法见下一节。先记下自己听到的，再看转写。
3. 取转写：`python3 -m core.cli clues --run "$RUN" --win w0001 --tools "$TOOLS"`。它会错，以原声为准。
4. 照卡上的 `fields` 写答卷，存成 `$OBS/w0001.answer.json`，时间都写本窗局部毫秒。
5. 交卷：`python3 -m core.cli submit --run "$RUN" --file "$OBS/w0001.answer.json"`。退回就照提示改了再交。

断了不用重来，`python3 -m core.cli status --run "$RUN"` 会说下一窗是哪个。对话压缩过，先重读规则再接着看。

**观众当时还不知道的事，不写回前面当正文。** 后面才揭晓的身份和原因，写在揭晓的那一窗。前面真的看错、听错了，才用 `fixes` 改。

## 四、怎么看、怎么听

三种搭配只差这里。

**Codex 自己看、自己听**
- 先取拼图：`python3 -m core.cli cutsheet --source "$SRC" --timeline "$TL" --run "$RUN" --win w0001 --out "$MEDIA/sheets"`
- 再照 [直接收原声](../ear/direct-audio.md) 把拼图和原声收进对话，嘴形图、放大图也一样。送一次图可能会丢几张，所以每次都用 `received` 回报真的看到、听到的，缺的补送，齐了才能交卷。

**Gemini 自己看、自己听**
- 卡上写着 `file` 和 `VideoOptions`。用读文件工具 `read_file` 打开 `$MEDIA/` 下的这个文件，`VideoOptions` 照抄，画面和声音会一起收到。
- 要看细的地方，出卡的命令加 `--zoom 起 止`，照新卡再读一次。
- 每窗看完立刻写答卷并交上去。对话长了，前面看过的视频会被丢掉。
- 帧数和有没有听到声音，按实际收到的写进 `reads`，程序没有办法替你核对。
- 片子码率高，`plan` 会停下，写着“超出渠道约束”。先在终端压一份小的，把 `env.sh` 里的 `SRC` 改成它，换一个 `WORK`，再从头备料：

  ```bash
  ffmpeg -i source.mp4 -map 0:v:0 -map 0:a:0 -vf "scale=-2:'min(1080,ih)'" -c:v libx264 -crf 23 -maxrate 1500k -bufsize 3000k -pix_fmt yuv420p -c:a aac -b:a 128k work/clip.mp4
  ```

**Claude 看，Codex 听**
- 拼图同 Codex 那一种。
- Claude 听不了声音，每窗都要送给 Codex 听：`python3 ear/listen.py --run "$RUN" --win w0001 --start 0 --end 窗长 --obs "$OBS" --why "整窗第一遍"`，窗长照抄卡上 `local_ms` 的第二个数
- 它只听声音。谁在说话、怎么写进底稿，由 Claude 看着画面定。没送听过的不能写 `heard`。
- 规则里“自己听不了声音时”一节要读。

## 五、收尾

全部窗口交完，按通用规则里的“收工和封存”做：比对声音、看脸对人、过一遍疑问、重写总述、收工检查、封存。

比嗓音的工具装没装，看自检，默认的 Python 里找不到不算没装。自检说缺，才写明没做：`python3 -m core.cli cast --run "$RUN" --skip "没装 pyannote，没有比过嗓音"`。

封存后的底稿不再改。接着生成最终稿，这是以后查找和核对用的一份文本，放在 `$WORK/04_final/final.md`：

```bash
python3 -m core.cli final --run "$RUN"
```

后来发现的错另写修订，写法见 [怎么写修订](revisions.md)，写完再运行一次上面这条。不要直接改最终稿，重新生成时会盖掉。里面各栏是什么意思，见 [最终稿格式](final-format.md)。

## 通用规则里这几处不用管

- `$KIT` 和 `window.py`、`listen_hints.py` 这些小脚本，这里没有附带，用上面的命令代替。
- “由外面的程序代做”“提前送听”，这里没有，都由你自己一步步做。
