# <picture><source media="(max-width: 700px)" srcset="assets/film2doc-mobile.webp"><img src="assets/film2doc.webp" alt="Film2Doc" width="100%"></picture>

<p align="center" class="cover-tagline" lang="en"><strong>Turn films and series into timestamped documents. Multimodal models log shots, visuals, dialogue, and sound for offline search, frame lookup, and AI analysis.</strong></p>

<p align="center" class="cover-description" lang="zh-CN"><strong>用多模态模型把电影和剧集转成带时间码的文档，记录镜头、画面、台词与声音，支持离线检索、定位原片与 AI 拉片分析</strong></p>

<p align="center" class="cover-links">
  <a href="#能做什么"><strong>能做什么</strong></a> · <a href="film2doc/sprite-fright.md">完整档案</a> · <a href="#工作流">工作流</a> · <a href="#快速开始">快速开始</a> · <a href="https://github.com/iPwnXX/Film2Doc/tree/en#readme">English</a>
</p>

<p align="center" class="demo-preview">
  <a href="https://ipwnxx.github.io/Film2Doc/index.html"><picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="assets/player-zh.jpg">
    <img src="assets/four-tracks-zh.webp" alt="《Sprite Fright》片段下方，镜头、画面、台词和声音记录随播放进度同步滚动。" width="100%">
  </picture></a><br>
  <b>四轨节选 02:12</b>　·　<a href="https://ipwnxx.github.io/Film2Doc/archive.html">全片 10:30 · 716 条记录</a>
</p>

<p class="demo-caption">Blender Studio 开放授权动画短片<strong>《Sprite Fright》</strong>节选。Film2Doc 建档后，离线回放时四轨记录随画面同步滚动。<br>
  10 分半的原片留下了 218 条镜头、276 条画面、110 条台词和 112 条声音记录。</p>

<p class="demo-more">更多长片与剧集，见 <a href="https://ipwnxx.github.io/Film2Doc/cases.html">多类型影视作品的建档实测&nbsp;→</a></p>

## 能做什么

- **给电影和剧集建档**　逐段分析画面和原声，生成带时间码的 Markdown 文档。
- **离线查找片段**　按台词、动作、画面中的文字或声音搜索，找到对应时间码。
- **回看原片与取帧**　载入同版片源，跳到对应镜头截图，或核对声音和动作的先后。
- **跨集拉片分析**　让 AI 追踪人物关系、道具去向和前后呼应，按集数和时间码回查。

## 工作流

模型的上下文窗口有限，看到片尾时，开场的细节可能已经被遗忘。Film2Doc 按时间顺序分段处理整部影片，把前情、人物和未解的问题写进下一段的任务卡。

<p align="center">
  <a href="assets/workflow.svg"><picture>
    <source media="(prefers-color-scheme: dark) and (max-width: 700px)" srcset="assets/workflow-mobile.svg">
    <source media="(max-width: 700px)" srcset="assets/workflow-mobile-light.svg">
    <source media="(prefers-color-scheme: dark)" srcset="assets/workflow.svg">
    <img src="assets/workflow-light.svg" alt="Film2Doc 先在本机分段，逐段核对声画并更新前情，最后封存底稿、独立复核并生成可检索的文档。">
  </picture></a>
</p>

1. **在本机准备素材。** 离线工具先检查音画时间是否连续，再切分影片，记下每段的起止时间。这样，段内的每条记录都能换算回原片时间。还可以预先检测切镜、转写对白，供模型对照原片核实。
2. **逐段建档，逐段检查。** 模型先读任务卡，再按统一规则看画面、听原声，给镜头、画面、台词和声音标上时间码。程序检查时间码和必填项，有问题就退回补正。检查通过后才保存记录、更新前情，进入下一段。
3. **看完全片，回查疑点。** 开场有一通电话，片尾才揭晓来电者是谁。这时回听开场，才能分清哪些是当时听错的，哪些是影片刻意留下的悬念。身份记在揭晓处。底稿封存后，再独立核对原片，把听错、看错的地方另记为修订，合入最终稿。

### Agent 接入

要分辨语气、画外音和环境声，至少要有一个模型能听到原声。[查看实测记录](TESTED.md)

| 模型方案 | 备注说明 |
| --- | --- |
| **Gemini**（Antigravity） | **Gemini 原生支持多模态输入，能同时看画面、听原声。** 即使不用 Film2Doc，也可以把带原声的视频片段直接交给 Gemini。处理长片时，Film2Doc 负责切段，[Antigravity 自带的工具负责抽帧](https://ipwnxx.github.io/Film2Doc/codex-harness.html#gemini)。 |
| **GPT-6.3 Astra** | **Astra 也能同时理解画面和原声。** 目前有两种调用方式。<br>**1. [Responses API](https://ipwnxx.github.io/Film2Doc/codex-harness.html#api)**　可以像使用 Gemini 一样，直接提交带原声的视频片段，让 Astra 结合画面和声音分析。API 单独计费。<br>**2. Codex Harness**　综合[目前的实测](https://ipwnxx.github.io/Film2Doc/codex-harness.html#codex)和[社区反馈](https://ipwnxx.github.io/Film2Doc/codex-harness.html#issues)，Codex Harness 可能限制了 Astra 的原生视频输入能力，但不妨碍 Astra 直接听原声。因此，Film2Doc 在本机抽帧拼图，再把拼图和原声分开交给 Astra 分析。 |
| **Claude Opus 5.6**（Claude Code）<br>搭配 Codex 或 Gemini | **这一代 Claude 能看图，但不支持原生音频输入。** Codex 或 Gemini 负责听原声，**Claude 主导分析并作最终判断**。它按时间码对照画面和听音结果，结合前后情节判断谁在说话、发生了什么，再决定如何写进底稿。 |

## 快速开始

下载[完整演示包 v0.1.0](https://github.com/iPwnXX/Film2Doc/releases/latest/download/Film2Doc-Demo.zip) · [最新版源码包](https://github.com/iPwnXX/Film2Doc/archive/refs/heads/main.zip)

<kbd>macOS / Linux</kbd> · <kbd>Python 3.12+</kbd> · <kbd>FFmpeg + ffprobe</kbd>

要使用全局语言设置，请解压上面的最新版源码包。演示包内附的是旧版程序。用 Codex 打开 README 所在的文件夹。仓库自带 [Film2Doc 技能](.agents/skills/film2doc/SKILL.md)，可以直接在项目里用。

> 按 START.md 安装 Film2Doc 并检查依赖。打开《Sprite Fright》示例，找出女孩和蜗牛说话的时间。有配套原片的话，截一张她蹲下的画面，附上来源。先别处理我的影片。

<details>
<summary><strong>在终端里安装和检索</strong></summary>

在仓库根目录运行。首次安装通常需要联网下载依赖。读取随包档案不会调用模型。

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install .
python3 -m core.doctor --ai codex
python3 -m film2doc demo --lang zh
python3 -m film2doc find work/demo/final.md Snail --track speech
```

打开 `work/demo/index.html`。如果有完整演示包，把最新版源码包解压在 `Demo` 下，运行示例时就能自动找到影片。其他位置的片源可在回看页选择。[取图和常用命令](START.md)

</details>

### 给自己的影片建档

新档案的目录和文件名统一用英文。底稿描述和最终稿正文使用同一种语言。项目技能会根据对话语言设置新档案的语言。要固定为中文，运行 `python3 -m film2doc config --lang zh`。把 `zh` 换成 `en` 可固定为英文，换成 `auto` 恢复自动识别。已有档案沿用原设置，片中台词和画面文字保留原文。

把有权交给模型处理的短片放到 `work/clip.mp4`。看片会把画面和原声发给你选的 AI 服务，消耗账号额度。下面是给 Codex 的建档请求。

> 用 Film2Doc 给 work/clip.mp4 建档。先告诉我画面和声音会发到哪里，大概需要多少时间和额度。等我确认范围再开始。看完后检查并封存底稿，生成最终稿。告诉我文件放在哪里，哪些地方还拿不准。

按[使用指南](START.md)操作，第一份档案在 `work/film1/04_final/final.md`。封存会检查文件是否齐全，保留当时的底稿。后来发现的错另记修订，再生成最终稿。回放和取图还需要原片，请保留原片和工作目录。

## 从档案查回原片

换个对话，单凭文字稿也能查剧情和人物关系。剧情梗概在片后总述里。看剧时每集单独建档，可以把几集的稿放在一起读。

| 使用场景 | 可以这样问 |
| --- | --- |
| 查找片段 | 有人打了一行字又删了。屏幕上写的什么？当时谁在说话？ |
| 人物关系 | 哪一集证实他们是兄妹？把之前的暗示也列出来，标上集数和时间。 |
| 避免剧透 | 我只看到第 8 分钟。导出这之前的节选，给新对话单独读。 |
| 核对画面 | 删字前后各截一帧，附上记录编号和实际帧时间。 |
| 同步回看 | 把原片和最终稿做成本地回看页，播放时跟着显示记录。 |

程序按字词和编号检索，AI 可以把模糊印象拆成几条线索，换词再查。想避开剧透，请留意片后章节、修订说明和全片搜索都会透露后续情节。

## 模型边界与免责声明

- **转写与听辨**　实测中，Codex 有时会概括歌词或部分敏感台词，无法保证逐字还原。Film2Doc 默认只记录歌词大意。模型也可能漏听或听错对白、环境声和音效，或把台词归给错误的说话人。引用台词前，请按时间码回听原片。
- **片源与版权**　请只使用你有合法访问权的影片。向第三方服务提交片段，或公开分享截图、台词和音视频前，请确认相应用途已获许可或有其他合法依据。Film2Doc 的开源许可不涵盖影片及其中的第三方内容。
- **数据与隐私**　已有档案可离线检索。使用在线模型建档时，相关服务会收到画面或声音。例如，使用随包提供的 Claude 方案时，Claude 接收画面，Codex 接收原声。提交前请核对所用账号的数据设置和服务条款，参阅 [OpenAI 数据控制](https://help.openai.com/en/articles/7730893-data-controls-in-chatgpt)、[Google Antigravity 条款](https://antigravity.google/terms/)和 [Claude 隐私设置](https://privacy.claude.com/en/articles/12109829-how-do-i-change-my-model-improvement-privacy-settings)。
- **人物与引用**　人物记录用于分析片中角色及其关系。请勿用 Film2Doc 识别或推断现实人物的身份。对外引用时，请注明哪些内容由 AI 生成，并区分原话、推断和存疑之处。

## 文档与许可

[建档过程与案例](https://ipwnxx.github.io/Film2Doc/workflow.html) · [看片流程](rules/viewing-guide.md) · [影视实测与已知局限](TESTED.md) · [首用反馈](FEEDBACK.md) · [第三方许可](THIRD_PARTY_NOTICES.md)

[Sprite Fright (2021)](https://studio.blender.org/projects/sprite-fright/pages/about/) © Blender Foundation | [studio.blender.org](https://studio.blender.org/), licensed under [CC BY 1.0](https://creativecommons.org/licenses/by/1.0/). 完整演示包保留原片，首页节选 00:13.625–02:25.625 并叠加四轨记录。静帧、原声、对白转写和截图中的影片内容沿用上述许可。Film2Doc 增加了时间码、记录与修订，和 Blender 无隶属关系，也未获其背书。

项目自己的代码和文档采用 [Apache-2.0](LICENSE) 许可。开发测试在仓库根目录运行。

```bash
python3 -m unittest discover -s tests -t .
```

<sub>联系作者 · X <a href="https://x.com/IpwnTw84781">@IpwnTw84781</a></sub>
