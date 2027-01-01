# 第一次用 Film2Doc

中文 · [English](START.en.md) · [首页](README.md)

只有最终稿，可以直接交给 AI 阅读。想看实物，解压 `Film2Doc-Demo.zip`，打开 `Demo/index.html` 播放《Sprite Fright》。想从头建档，再安装下面的工具。

## 安装到这个项目

下载仓库的 ZIP 并解压，或用 Git 克隆。打开包含这份文件的文件夹，里面应该同时有 `core`、`ear` 和 `pyproject.toml`。让 Codex 做也可以。

> 按 START.md 在当前项目里安装 Film2Doc，只建项目虚拟环境。检查缺什么，先不要动系统配置、下载大模型或处理我的影片。

需要 macOS 或 Linux、Python 3.12 以上、FFmpeg 和 ffprobe。看片前的自检还会检查工作盘有无 5 GB 可用空间，长片可能需要更多。开发者可以直接运行以下命令。

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install .
python3 -m core.doctor --ai codex
```

安装点号代表当前这份源代码。请勿按同名包从网上安装。首次安装需要下载构建依赖和 PyYAML。每次重开终端，在项目根目录重新运行 `source .venv/bin/activate`。如果 Codex 的工作区无法联网，可以在自己的终端执行安装，再让它用现成环境。无需把密钥交给 AI。缺 ffmpeg 或 Python 时，先安装系统适用的版本。自检只报告情况。

如果已备齐与本机系统和 Python 版本相配的依赖包，可以离线装。例如依赖在项目旁边的 wheels 目录，在虚拟环境里用 `python3 -m pip install --no-index --find-links ../wheels .` 替代上面的安装命令。目录含空格时，直接给 `--find-links` 传带引号的路径。用环境变量 `PIP_FIND_LINKS` 传绝对路径，pip 可能拆错，误报找不到 setuptools。下载包里不含这些依赖。

安装只影响当前目录。仓库带有[项目技能](.agents/skills/film2doc/SKILL.md)。客户端没有发现它时，直接让 Codex 读这个文件即可。没有修改全局设置。

## 搜索《Sprite Fright》

源码包附有[完整档案](film2doc/sprite-fright.md)和[本机搜索页](guide/index.html)，下载后就能读。打开页面，选“全片搜索”，搜“蜗牛”找画面，搜 “Snail” 找英文对白。记录含后续情节。以下命令把档案和回看页放进新的 `work/demo/`，无需模型。

```bash
python3 -m film2doc demo --lang zh
python3 -m film2doc find work/demo/final.md Snail --track speech
python3 -m film2doc find work/demo/final.md 录音机
```

打开 `work/demo/index.html`。示例已生成过就直接打开，换目录可以用 `--out`。录音机有 14 条记录。点 06:46 的片段，再看片尾 09:27，比较两处的样子。

**取一帧。** 只有完整演示包附带影片。把当前版本的源码目录放在 `Demo` 下，在源码目录里安装并运行命令。影片位于上一级的 `demo` 文件夹，执行以下命令会生成 `work/demo/snail.png` 和记录实际帧时间的 `work/demo/snail.json`。

```bash
python3 -m film2doc frame --source ../demo/sprite-fright.mp4 --doc work/demo/final.md --id w0001-sp-0023 --at 18.5 --out work/demo/snail.png
```

有同版影片放在别处，可以在回看页选片，取图时把 `--source` 换成它的实际路径。也可以用 `demo --video` 指定本机影片。若只想测试本机能否合成视频和声音，可运行 `python3 -m film2doc demo --test-clip --out work/check`，需要 FFmpeg 支持 libx264 与 AAC。

## 换成自己的片子

运行 `python3 -m film2doc config` 查看语言及文件位置。设置保存在 `~/.config/film2doc/config.json`（也支持 `XDG_CONFIG_HOME`）。初次运行时程序读取终端语言。自动模式下，项目技能会保存对话语言。要固定中文，运行 `python3 -m film2doc config --lang zh`。`zh` 和 `en` 分别代表中文和英文，换成 `auto` 恢复自动识别。只改一次，在命令后加 `--lang zh`。下面的备料命令沿用当前语言设置。

新档案的目录和文件名统一用英文。底稿描述和最终稿正文使用同一种语言。新任务将语言记入计划。更改偏好不动旧目录和旧稿。载入环境后用 `$DOC` 取最终稿路径。旧版任务继续用原路径。模型按计划语言写描述，台词、画面原字和既有样例照原样保留。部分底层诊断和参考资料仍是中文。

选一段有权交给所选 AI 服务处理的短片。放进工作区，例如 `work/clip.mp4`。避免在文件名里透露片名。先说清只建哪一段。下面的命令以整份短片为例。

> 用 Film2Doc 给 work/clip.mp4 建档。请先说清画面和声音交给哪个服务、可能耗费多少时间和额度、有没有缺少的工具。确认范围之后自己看图听原声，做到封存和最终稿。不要向其他模型转交。

```bash
python3 -m film2doc prepare --source work/clip.mp4 --work work/film1
source work/film1/env.sh
python3 -m core.cli status --run "$RUN"
```

这三条命令只在本机备料、查进度。**还没有开始看片。** 接下来在仓库根目录让支持收图和原声的 Codex 对话按[项目技能](.agents/skills/film2doc/SKILL.md)继续。它需要阅读[看片做法](rules/viewing-guide.md)和[通用规则](rules/viewing-rules.md)，从下一段看起。把其中的 `source ./env.sh` 换为上面那条 `source work/film1/env.sh`。已经备好的任务无需再跑备料命令。

- 只看一段，给 `prepare` 加 `--start 0:01:15 --end 0:02:00`。时间从原片开头算。建立时间表仍会读取整份片源。
- 简易方式先用固定时段，模型自己看切镜、听原声，可能切断台词。已装好可选工具时加 `--cuts` 启用切镜检测、加 `--asr` 启用本机 Whisper 转写。即使只安排看一段，这两种处理也会额外读取整份文件。转写只是线索，不能替代原声。用 `--window 30` 可指定目标窗长（秒），不能同时加转写。
- 默认是 Codex 自己听和看。其他搭配按看片做法选 `--ai gemini` 或 `--ai claude`。遇到权限或收声问题，保留现场，告诉用户实际缺口。支持文字对话不等于能接收原声。
- 每部片或每集选不同的 `--work`。按此流程各集独立建档。比较多集时给新对话多份最终稿，要求注明集数和依据。此入口没有自动生成整季索引。
- 若中断，找到原来的 `env.sh`，只运行上面后两条。看完、核查收尾并封存后，再运行 `python3 -m core.cli final --run "$RUN"`。程序会写出或重新生成最终稿，自己发现的错要[另记修订](rules/revisions.md)。

### 一段 23 秒的真实试用

给 `prepare` 加 `--window 12` 后，为什么第一段只负责前 10 秒？这次计划预留两秒重叠，又把不足一小段的片尾并进后一段。目标窗长和实际时长可以不同。

| 窗口 | 负责的原片范围 | 切出来给 AI 看和听的范围 | 交卷填的局部时间 |
|---|---|---|---|
| 第一窗 | 0–10 秒 | 0–11 秒 | 0–11000 毫秒 |
| 第二窗 | 10–23 秒 | 9–23 秒 | 0–14000 毫秒 |

模型按每段从零开始的角标填写。例如第二窗的 1500 毫秒，对应原片 10.5 秒。回看和截图用原片时间。这声喊叫在两窗听起来不一样，程序留下两条。引用时搜“两段重叠处没对上”，回原片核实。若中断，进入原来的环境并查进度，别重做已经收下的第一窗。

## 文件放在哪里

| 在 work/film1 里找 | 可以用来做什么 |
|---|---|
| `04_final/final.md` | 首先打开它。目录能定位到各段和片后章节。把它交给另一个 AI 读，查看总述、人物、疑问、证据和缺项。 |
| `01_draft/`、`02_observations/`、`03_seal/` | 分别保留原始记录、答卷等观测、校验清单。封存后不改原件。 |
| `corrections.jsonl` | 有封存后的修订才会出现，和底稿一起保留才能重建新版。 |
| `timeline.json`、`env.sh`、`media/` | 片源指纹及时间表、本机路径、工作素材。要复查或续看，保存工作目录和原片。换电脑后路径可能要调整。 |

片尾总述和人物资料可能剧透，也可能有缺项。只读到某个时刻时，说明截止时间并略过片后章节和修订说明。格式详见[最终稿格式](rules/final-format.md)。

跨集查证建议直接读每集最新的最终稿。接着看下一集时，程序带入的旧信息可能没有上一集封存后的修订。旧流程的 `recall` 超过 40 条时只列前 15、后 25 条，剧情摘要最多展示 20 处。下文的 `find` 对一份最终稿列出全部命中的现行四轨记录。

## 回到画面

```bash
source work/film1/env.sh
python3 -m film2doc player "$DOC" --video "$SRC" --out "$WORK/review.html"
python3 -m film2doc find "$DOC" 灯塔 雨衣 --track visual
```

双击 `review.html`。若想直接跳回某条记录，可在浏览器地址末尾加 `#record=w0001-vi-0004`，换成实际编号。这会打开全片搜索并定位，按播放键再看。省去 `--video "$SRC"` 就不写入视频路径，打开网页时再选原片。文件在本机播放，格式由浏览器决定。打不开时试用同时间轴的 H.264/AAC MP4。网页里有原文，关联视频时也有相对路径，分享之前请检查。网页里的时间跳转适合回看，按帧核对请用下面的命令。

> 我只记得有人把什么东西放回桌上。换几个说法查动作、前后的对话和声音，比较可能的场景。给出原片时间和记录号。找到后截一张能说明动作的图，告诉我为什么选它。

`find` 对四轨现行记录做字词匹配，多词有一个命中就列出，加 `--all` 要求同一条全中。加 `--before 2:00` 只列结束时间不晚于两分钟的记录。加 `--json` 输出详情。模糊描述靠 AI 拆线索，换词、前后互证，再看原片。没搜到不能断定没发生。

```bash
python3 -m film2doc frame --source "$SRC" --timeline "$TL" --doc "$DOC" --id RECORD_ID --out "$WORK/still.png"
```

把 `RECORD_ID` 换成实际记录号。默认取区间中点，想看动作前后可以加 `--at 0:01:23.450`，每次换个输出名。仅按时间取图时可省去稿件和编号。图片旁的 JSON 记录原片和图片指纹、请求时间和实得帧时间。按记录取图时，`inside_record` 看请求时刻是否在区间里，`decoded_start_inside_record` 看这一帧从何时开始显示。正好卡在动作交界时，两者可能不同。原片版本不明时不能保证对得上。截图和网页不会覆盖已有同名输出。

## 只读到这里

不想让 AI 提前知道结局时，在新对话打开原稿之前，先在本机导出四轨节选。例如只看到第八分钟：

```bash
python3 -m film2doc excerpt work/film1/04_final/final.md --before 8:00 --out work/so-far.md
```

只把 `work/so-far.md` 交给新对话。跨过截止点的记录、修订说明和片后章节都不在里面。若正文自身提前写出结局，程序不能识别。
