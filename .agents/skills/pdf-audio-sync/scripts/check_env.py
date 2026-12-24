#!/usr/bin/env python3
"""
Prerequisite checker for the `pdf-audio-sync` skill.
Verifies Python version, FFmpeg, required Python packages, and the bundled
offline faster-whisper model (including JSON integrity of tokenizer.json).

Prints clear, friendly Chinese + English messages with exact fix commands.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
BUNDLED_MODEL_DIR = SKILL_DIR / "models" / "faster-whisper-base.en"
REQUIRED_MODEL_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")
REQUIRED_PACKAGES = (
    ("faster_whisper", "faster-whisper"),
    ("ctranslate2", "ctranslate2"),
    ("onnxruntime", "onnxruntime"),
    ("numpy", "numpy"),
    ("pymupdf", "pymupdf"),
)


def find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in (
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        "/usr/bin/ffmpeg",
    ):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def ffmpeg_install_hint() -> str:
    sys_name = platform.system()
    if sys_name == "Darwin":
        return "brew install ffmpeg"
    if sys_name == "Windows":
        return "winget install Gyan.FFmpeg  # 或 choco install ffmpeg"
    return "sudo apt update && sudo apt install -y ffmpeg"


def check_environment(model_override: str | None = None, verbose: bool = True) -> dict:
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Python version
    py_ver = sys.version_info
    if py_ver < (3, 10):
        errors.append(
            f"Python 版本过低：{py_ver.major}.{py_ver.minor}（需要 >= 3.10）。\n"
            f"  建议：使用 Python 3.12 创建虚拟环境：\n"
            f"    python3.12 -m venv .venv && .venv/bin/pip install -r <requirements>"
        )

    # 2. FFmpeg
    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        errors.append(
            "未检测到 FFmpeg（用于音频转 16kHz WAV 与静音检测）。\n"
            f"  请先安装：{ffmpeg_install_hint()}"
        )

    # 3. Python packages
    missing_pkgs: list[str] = []
    for mod_name, pip_name in REQUIRED_PACKAGES:
        try:
            __import__(mod_name)
        except Exception:
            missing_pkgs.append(pip_name)
    if missing_pkgs:
        pkg_str = " ".join(missing_pkgs)
        errors.append(
            f"缺少必要的 Python 依赖：{', '.join(missing_pkgs)}\n"
            f"  请运行以下命令安装：\n"
            f"    {sys.executable} -m pip install {pkg_str}"
        )

    # 4. Offline model check
    resolved_model: str | None = None
    if model_override:
        mp = Path(model_override)
        if mp.exists() and mp.is_dir():
            resolved_model = str(mp)
        else:
            # Treat as Hugging Face model name (e.g. "base.en")
            resolved_model = model_override
            warnings.append(
                f"指定的模型路径 '{model_override}' 不是本地目录，将尝试通过 Hugging Face 在线加载。"
            )
    else:
        for candidate in (BUNDLED_MODEL_DIR, Path.cwd() / "models" / "faster-whisper-base.en"):
            if candidate.is_dir():
                resolved_model = str(candidate)
                break
        if resolved_model is None:
            resolved_model = "base.en"
            warnings.append(
                "未找到内置/本地模型目录 models/faster-whisper-base.en/，将尝试从 Hugging Face 下载 base.en（需联网）。"
            )

    if resolved_model and Path(resolved_model).is_dir():
        mp = Path(resolved_model)
        missing_files = [f for f in REQUIRED_MODEL_FILES if not (mp / f).is_file()]
        if missing_files:
            errors.append(
                f"本地模型目录不完整：{mp}\n"
                f"  缺少文件：{', '.join(missing_files)}\n"
                f"  请重新拷贝完整模型目录或使用 --model base.en 在线下载。"
            )
        else:
            tok_path = mp / "tokenizer.json"
            try:
                json.loads(tok_path.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(
                    f"模型文件 tokenizer.json 无法解析（可能包含异常转义符或下载损坏）：\n"
                    f"  文件：{tok_path}\n"
                    f"  错误：{exc}"
                )

    result = {
        "ok": len(errors) == 0,
        "python": f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}",
        "ffmpeg": ffmpeg_bin,
        "model": resolved_model,
        "errors": errors,
        "warnings": warnings,
    }

    if verbose:
        print("=== PDF Audio Sync 环境检查 ===")
        print(f"Python : {result['python']} ({sys.executable})")
        print(f"FFmpeg : {result['ffmpeg'] or '未找到'}")
        print(f"Model  : {result['model']}")
        if warnings:
            print("\n[提示]")
            for w in warnings:
                print(f"  - {w}")
        if errors:
            print("\n[需要修复的问题]")
            for i, e in enumerate(errors, 1):
                print(f"  {i}. {e}")
        else:
            print("\n✅ 环境检查全部通过，可以直接运行音画同步！")

    return result


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Check environment for pdf-audio-sync")
    parser.add_argument("--model", type=str, default=None, help="Optional model directory or name")
    args = parser.parse_args()
    res = check_environment(model_override=args.model, verbose=True)
    sys.exit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
