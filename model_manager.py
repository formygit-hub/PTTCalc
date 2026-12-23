# -*- coding: utf-8 -*-
"""
模型管理：后端模型元数据、本地就绪检测、下载与解压。

- 离线后端（sherpa 系 / vosk）：模型文件放在 models 目录，可一键下载，也可手动浏览放置。
- whisper：faster-whisper 首次运行自动从缓存下载，无需手动。
- google：联网接口，无本地模型。

下载走标准库 urllib，流式写入并回调进度；解压支持 tar.bz2 与 zip。
本模块只做文件与网络逻辑，不依赖 Qt，便于在无界面环境自检。
"""
from __future__ import annotations

import glob
import os
import tarfile
import urllib.request
import zipfile
from typing import Callable, Optional

from config_store import app_dir

# 进度回调：(已下载字节, 总字节；总字节未知时为 0)
ProgressCb = Optional[Callable[[int, int], None]]

# 后端 -> 模型元数据
BACKEND_MODELS: dict = {
    "sensevoice": {
        "kind": "sherpa",
        "archive": "tar.bz2",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
               "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2",
        "dirname": "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09",
        "note": "约 227MB，中文 CER 约 8%，精度/速度/体积最均衡（本包已内置）",
    },
    "paraformer": {
        "kind": "sherpa",
        "archive": "tar.bz2",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
               "sherpa-onnx-paraformer-zh-small-2024-03-09.tar.bz2",
        "dirname": "sherpa-onnx-paraformer-zh-small-2024-03-09",
        "note": "内置 small 版；如需 Large 高精度版，下载后在目录框手动选择",
    },
    "xasr": {
        "kind": "sherpa",
        "archive": "tar.bz2",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
               "sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03.tar.bz2",
        "dirname": "sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03",
        "note": "中英双语带标点，支持热词提权",
    },
    "vosk": {
        "kind": "vosk",
        "archive": "zip",
        "url": "https://alphacephei.com/vosk/models/vosk-model-cn-0.22.zip",
        "dirname": "vosk-model-cn-0.22",
        "note": "约 1.3GB 流式大模型，磁盘与内存占用较高",
    },
    "whisper": {
        "kind": "auto",
        "archive": None,
        "url": "",
        "dirname": "",
        "note": "faster-whisper 首次运行自动下载模型，无需手动放置",
    },
    "google": {
        "kind": "none",
        "archive": None,
        "url": "",
        "dirname": "",
        "note": "联网识别接口，无需本地模型",
    },
}

SHERPA_BACKENDS = ("sensevoice", "paraformer", "xasr")


def models_root(cfg: dict) -> str:
    root = cfg.get("model_dir") or os.path.join(app_dir(), "models")
    return os.path.abspath(root)


def resolve_dir(backend: str, cfg: dict) -> str:
    """后端期望的本地模型目录。sherpa 系优先用自定义 sherpa_model_dir。"""
    meta = BACKEND_MODELS.get(backend)
    if meta is None:
        return ""
    if backend in SHERPA_BACKENDS and cfg.get("sherpa_model_dir"):
        return os.path.abspath(str(cfg["sherpa_model_dir"]))
    if backend == "vosk":
        return os.path.abspath(cfg.get("vosk_model") or os.path.join(models_root(cfg), meta["dirname"]))
    return os.path.join(models_root(cfg), meta["dirname"])


def detect_ready(backend: str, cfg: dict) -> tuple[bool, str]:
    """检测本地模型是否就绪。返回 (就绪, 说明)。"""
    if backend == "auto":
        return True, "自动挑选，不单独检测模型"
    meta = BACKEND_MODELS.get(backend)
    if meta is None:
        return False, "未知后端"
    kind = meta["kind"]
    if kind == "auto":
        return True, "运行时自动下载，无需检查本地文件"
    if kind == "none":
        return True, "联网接口，无需模型"

    directory = resolve_dir(backend, cfg)
    if not os.path.isdir(directory):
        return False, f"目录不存在：{directory}"

    if kind == "sherpa":
        onnx = glob.glob(os.path.join(directory, "**", "*.onnx"), recursive=True)
        tokens = os.path.isfile(os.path.join(directory, "tokens.txt"))
        if onnx and tokens:
            return True, f"模型就绪：{os.path.basename(directory)}"
        return False, "缺少 onnx 模型或 tokens.txt"
    if kind == "vosk":
        has_am = os.path.isdir(os.path.join(directory, "am"))
        has_conf = os.path.isdir(os.path.join(directory, "conf"))
        if has_am or has_conf:
            return True, f"模型就绪：{os.path.basename(directory)}"
        return False, "Vosk 模型目录不完整（缺 am/conf）"
    return False, "未知模型类型"


def _download_file(url: str, dest: str, progress: ProgressCb) -> None:
    """流式下载到 dest，回调进度。"""
    req = urllib.request.Request(url, headers={"User-Agent": "PTTCalc/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)


def _extract(archive: str, archive_type: str, target_root: str) -> None:
    """解压压缩包到 target_root。"""
    if archive_type == "zip":
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(target_root)
    elif archive_type == "tar.bz2":
        with tarfile.open(archive, "r:bz2") as tf:
            tf.extractall(target_root)
    elif archive_type == "tar.gz":
        with tarfile.open(archive, "r:gz") as tf:
            tf.extractall(target_root)
    else:
        raise ValueError(f"不支持的压缩格式：{archive_type}")


def download_model(backend: str, cfg: dict, progress: ProgressCb = None) -> tuple[bool, str]:
    """下载并解压指定后端模型。返回 (是否成功, 说明)。"""
    meta = BACKEND_MODELS.get(backend)
    if meta is None:
        return False, "未知后端"
    if meta["kind"] in ("auto", "none"):
        return True, BACKEND_MODELS[backend]["note"]

    root = models_root(cfg)
    os.makedirs(root, exist_ok=True)
    # 解压落点：与 resolve_dir 期望目录对齐；自定义目录不存在时回退模型根目录
    target_dir = resolve_dir(backend, cfg)
    extract_root = os.path.dirname(target_dir) or root
    os.makedirs(extract_root, exist_ok=True)
    archive_name = os.path.basename(meta["url"])
    archive_path = os.path.join(root, archive_name)

    try:
        if not os.path.isfile(archive_path):
            _download_file(meta["url"], archive_path, progress)
        _extract(archive_path, meta["archive"], extract_root)
        # 解压后校验
        ready, detail = detect_ready(backend, cfg)
        if ready:
            return True, f"下载完成，{detail}"
        return False, f"解压完成但校验未通过：{detail}"
    except Exception as e:  # 网络/解压/磁盘异常统一收敛为提示
        return False, f"下载失败：{type(e).__name__}: {e}"
    finally:
        # 保留压缩包便于断档续传；如需节省空间可改为删除 archive_path
        pass


def open_directory(backend: str, cfg: dict) -> str:
    """返回该后端当前模型目录（供浏览定位；不存在时返回 models 根目录）。"""
    directory = resolve_dir(backend, cfg)
    if os.path.isdir(directory):
        return directory
    return models_root(cfg)
