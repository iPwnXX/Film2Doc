# Sprite Fright · 影片、原声与画面 / Film, soundtrack and stills

[Sprite Fright (2021)](https://studio.blender.org/projects/sprite-fright/pages/about/) © Blender Foundation | [studio.blender.org](https://studio.blender.org/), licensed under [CC BY 1.0](https://creativecommons.org/licenses/by/1.0/).

演示包收录完整未剪辑影片，保留片中原声与歌曲。只调整 MP4 的播放器跳转索引，所有音视频数据保持原样。源码包与演示页使用了片中静帧、对白转写和四轨预览。首页预览节选原片 00:13.625–02:25.625，缩放后叠加记录和波形。Film2Doc 添加了时间码、AI 观察、修订和检索界面。项目自身的 Apache-2.0 许可不涵盖这些第三方素材。Film2Doc 和 Blender 无隶属关系，也未获其背书。

The demo includes the unedited film with its original audio and songs as heard in the film. Only the MP4 seek index was adjusted. Audio and video packets are unchanged. The source and demo use stills and transcribed dialogue. The README preview scales an excerpt (00:13.625–02:25.625) and adds timed notes and a waveform. Film2Doc added timestamps, AI observations, revisions and search tools. The project's Apache-2.0 license excludes the third-party film material. Film2Doc is not affiliated with or endorsed by Blender.

# README 横幅 / README banners

电脑和手机横幅中的影视画面归各自权利人所有，不适用项目的 Apache-2.0 许可或演示短片的 CC BY 1.0 许可。图中的英文说明由观影笔记翻译、缩写而来。

The film and television stills in both README banners belong to their respective rights holders. Neither the project's Apache-2.0 license nor the demo film's CC BY 1.0 license covers them. The English captions are condensed translations of viewing notes.

# 第三方工具与模型

这个仓库不附带下列工具或模型。安装项目时会安装 PyYAML。FFmpeg 和 ffprobe 由使用者准备。简易流程可以直接由看片对话找切镜、听声音，按需选用额外的本机工具。各项许可请以原项目页面为准。

| 名称 | 用来做什么 | 要不要装 | 许可 | 原项目 |
|---|---|---|---|---|
| PyYAML | 读配置 | 必需 | MIT | https://github.com/yaml/pyyaml |
| FFmpeg | 读影片、取画面和声音 | 必需 | LGPL 2.1 或更新版本；有些安装包按 GPL 编译 | https://ffmpeg.org/legal.html |
| PySceneDetect | 找镜头切换 | 可选，启用切镜检测时用 | BSD-3-Clause | https://github.com/Breakthrough/PySceneDetect |
| OpenCV | 同上 | 可选，启用切镜检测时用 | Apache-2.0 | https://github.com/opencv/opencv |
| NumPy | 同上 | 可选，启用切镜检测时用 | BSD-3-Clause | https://github.com/numpy/numpy |
| whisper.cpp | 本机转写台词 | 可选，启用本机转写时用 | MIT | https://github.com/ggml-org/whisper.cpp |
| Whisper 模型 | 同上 | 可选，启用本机转写时用 | MIT | https://github.com/openai/whisper |
| pyannote.audio | 按嗓音核对是不是同一个人 | 可选 | MIT | https://github.com/pyannote/pyannote-audio |
| speaker-diarization-community-1 模型 | 同上 | 可选，下载前要在网页上同意条件 | CC BY 4.0 | https://huggingface.co/pyannote/speaker-diarization-community-1 |
| Demucs | 拆开人声和配乐 | 可选 | MIT | https://github.com/adefossez/demucs |

Codex、Antigravity 和 Claude 是各家自己的服务，按各家的条款使用。
