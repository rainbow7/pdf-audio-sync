# pdf-audio-sync

将**带文本层的 PDF 绘本/章节书**与**有声书音频（MP3/M4A/WAV）**进行离线词级音画同步，生成标准 `.sync.json` v2 时间轴、归一化词坐标、渲染页图以及交互式**屏幕点读网页 Demo**。

内置自包含的 Agent Skill：`.agents/skills/pdf-audio-sync/`（已内置离线 `faster-whisper-base.en` 模型），开箱即用。

---

## 核心特性

- **时间与空间解耦**：`.sync.json` v2 仅存时间轴与文本（不含像素坐标），词级坐标以 `[0, 1]` 归一化单独存储，适配任意缩放与双页拼屏。
- **离线词级对齐**：`PyMuPDF` 提取文本层 + `faster-whisper base.en`（CPU `int8`）识别 + `SequenceMatcher` 全局单调对齐 + FFmpeg 静音吸附（`-32dB / 0.2s`，`±240ms`）。
- **高质量断句与对齐**：自动跳过封面/纯插画页、过滤底部纯数字页码、拆分破折号连词（如 `There—at`）、保留引号对话归属标签（如 `“A monster!” said Annie.`）。
- **可复用缓存**：缓存转写词（`_tmp_asr_words.json`）和静音区间（`_tmp_silences.json`），二次调参无需重跑 ASR。
- **交互式点读 Demo**（`demo/`）：单/双页切换、句级/词级高亮、**屏幕点读**（点击任意句子播完自动暂停）、盲听遮字、点词发音、打点校准及导出 `.sync.json`。
- **内置环境预检**：`check_env.py` 自动检测 Python、FFmpeg、依赖包和内置模型完整性，并给出友好安装/修复提示。

---

## 目录结构

```text
.
├── .agents/skills/pdf-audio-sync/       # 自包含 Skill（可直接复制复用）
│   ├── SKILL.md                         # 工作流说明
│   ├── models/faster-whisper-base.en/   # 内置离线模型（model.bin 通过 Git LFS 托管）
│   ├── references/
│   │   ├── schema.md                    # .sync.json v2 与归一化词坐标规范
│   │   └── troubleshooting.md           # 常见问题与避坑指南
│   └── scripts/
│       ├── check_env.py                 # 前置环境检查
│       ├── align_sync.py                # 离线提取、渲染与词级对齐 CLI
│       └── verify_sync.py               # 结果完整性校验
├── demo/                                # 交互式点读阅读器示例（p5–p63）
│   ├── index.html
│   ├── demo_data.js
│   ├── full.sync.json
│   ├── pages_meta_full.json
│   └── assets/                          # 渲染页图
└── tools/align_sync.py                  # 项目内对齐脚本
```

> 注：本仓库不包含原书版权素材（`Resources/` 已在 `.gitignore` 中忽略）。

---

## 克隆仓库（重要：含 Git LFS 模型）

仓库中 `.agents/skills/pdf-audio-sync/models/faster-whisper-base.en/model.bin`（138 MB）使用 **Git LFS** 托管。克隆前请先安装并初始化 `git-lfs`：

```bash
# macOS
brew install git-lfs
git lfs install

git clone https://github.com/rainbow7/pdf-audio-sync.git
cd pdf-audio-sync
```

如果克隆后发现 `model.bin` 只有几百字节（LFS 指针文件），执行：

```bash
git lfs pull
```

---

## 环境准备与检查

### 1. 安装 FFmpeg 与 Python 依赖

```bash
# macOS
brew install ffmpeg

# 创建虚拟环境并安装依赖（推荐 Python 3.12）
python3.12 -m venv .venv
.venv/bin/pip install faster-whisper ctranslate2 onnxruntime numpy pymupdf
```

### 2. 运行前置环境检查

```bash
.venv/bin/python .agents/skills/pdf-audio-sync/scripts/check_env.py
```

看到 `✅ 环境检查全部通过，可以直接运行音画同步！` 即可开始。

---

## 快速开始

### 1. 生成全书 `.sync.json` v2 与页图

```bash
.venv/bin/python .agents/skills/pdf-audio-sync/scripts/align_sync.py \
  --pdf "path/to/book.pdf" \
  --mp3 "path/to/book.mp3" \
  --start-page 5 \
  --end-page 63 \
  --full \
  --render-pages \
  --update-demo
```

常用参数：
- `--max-sec 360`：仅用前 360 秒音频快速试跑。
- `--reuse-asr`：复用已缓存的 `_tmp_asr_words.json` 和 `_tmp_silences.json`。
- `--model <dir_or_name>`：指定其他 Whisper 模型（如非英文书籍的多语言模型）。
- `--out-sync` / `--out-meta`：自定义输出 JSON 路径。

### 2. 校验输出完整性

```bash
.venv/bin/python .agents/skills/pdf-audio-sync/scripts/verify_sync.py \
  --sync demo/full.sync.json \
  --assets demo/assets
```

### 3. 本地预览点读 Demo

将原书音频放入 `demo/index.html` 中 `<audio>` 指向的路径（默认 `../Resources/...`）后，使用 IPv4 启动本地静态服务（避免 Chrome 访问 `localhost` 时大音频 Range 请求报错）：

```bash
python3 -m http.server 8000 --bind 127.0.0.1
```

浏览器打开：`http://127.0.0.1:8000/demo/`

---

## 作为 Agent Skill 复用

将 `.agents/skills/pdf-audio-sync/` 整个目录复制到目标项目的 `.agents/skills/` 下（或全局目录 `~/.gemini/config/skills/`），在支持 Skill 的 Agent 中直接提供 PDF 和 MP3 路径即可自动执行前置检查、对齐与校验流程。

---

## 文档索引

- [.sync.json v2 数据规范](.agents/skills/pdf-audio-sync/references/schema.md)
- [常见问题与避坑指南](.agents/skills/pdf-audio-sync/references/troubleshooting.md)
