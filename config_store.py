# -*- coding: utf-8 -*-
"""
配置存储：默认值、枚举、读写。

后台服务（daemon）与设置界面（settings_ui）共用同一份配置，避免两边各写一份默认值。
配置文件默认放在程序（或 exe）旁的 config.json；打包后可写目录取 exe 所在目录，
而不是 PyInstaller 解压的临时目录 _MEIPASS。
"""
from __future__ import annotations

import json
import os
import sys
from typing import Optional

# ---- 枚举 -----------------------------------------------------------------
# 贴回模式：equation=列公式(1+1=2) / result=只出结果(2) / raw=贴识别原文
MODES = ["equation", "result", "raw"]
MODE_LABELS = {
    "equation": "列公式（1+1=2）",
    "result": "只出结果（2）",
    "raw": "贴识别原文",
}

# 识别后端（auto 为自动挑选）
BACKENDS = ["auto", "sensevoice", "paraformer", "xasr", "vosk", "whisper", "google"]
BACKEND_LABELS = {
    "auto": "自动挑选（按精度顺序）",
    "sensevoice": "SenseVoice-Small int8（推荐，离线）",
    "paraformer": "Paraformer-Large（高精度，离线）",
    "xasr": "X-ASR Zipformer（中英双语，离线）",
    "vosk": "Vosk 大模型（离线流式）",
    "whisper": "faster-whisper（本地，较慢）",
    "google": "Google 语音（联网兜底）",
}


def app_dir() -> str:
    """程序可写目录：打包后为 exe 所在目录，开发态为脚本所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def default_config_path() -> str:
    return os.path.join(app_dir(), "config.json")


DEFAULTS: dict = {
    # ---- 贴回与交互 ----
    "mode": "equation",             # equation | result | raw
    "hotkey": "f2",                 # 语音输入快捷键（按住说话，按 mode 贴回，默认列公式）
    "result_hotkey": "",           # 只出结果快捷键（按住说话，始终只贴结果；空=不启用）
    "exit_hotkey": "ctrl+alt+q",   # 退出服务热键，null/空 禁用
    "hold_mode": True,             # Windows 长短按区分：短按原样打字，长按才触发语音且不敲键
    "hold_delay": 0.20,            # 长按判定阈值（秒）
    "max_hold": 30.0,              # 单次按住最长录音秒数，到时强制停止；0=禁用兜底
    "trigger": "计算",              # 触发命令词
    "strict_trigger": True,         # 只认触发词开头
    "trigger_aliases": [],          # 非严格模式补充别名，如 ["算一下", "帮我算"]
    "domain_correct": True,         # 封闭领域同音纠错
    "speak_result": False,          # 朗读结果（可选，需 pyttsx3）
    "restore_clipboard": True,      # 粘贴后还原原剪贴板
    "restore_delay": 0.3,
    "degrees": True,                # 三角函数角度制
    "digits": 10,                   # 结果最大小数位

    # ---- 识别后端 ----
    "backend": "sensevoice",
    "sherpa_model_dir": None,       # 自定义 sherpa 模型目录；留空用默认目录
    "num_threads": 2,
    "use_itn": False,
    "hotwords_file": "",
    "hotwords_score": 2.0,
    "vosk_model": os.path.join(app_dir(), "models", "vosk-model-cn-0.22"),
    "vosk_grammar": None,
    "whisper_model": "large-v3-turbo",
    "whisper_compute_type": "int8",
    "whisper_prompt": "以下是普通话说的算术算式，包含数字和加减乘除。",
    "language": "zh-CN",
    "model_dir": os.path.join(app_dir(), "models"),  # 模型下载根目录

    # ---- 开机自启动（用户意图；实际状态以注册表为准）----
    "autorun": False,

    # ---- 日志 ----
    "log_file": os.path.join(app_dir(), "ptt_calc.log"),
}


def load_config(path: Optional[str] = None) -> dict:
    """读取配置，缺失项用默认值补齐；文件损坏时回退默认并打印告警。"""
    cfg = dict(DEFAULTS)
    p = path or default_config_path()
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                user = json.load(f)
            if isinstance(user, dict):
                cfg.update(user)
        except Exception as e:
            print(f"[配置] 读取失败，使用默认配置：{e}", file=sys.stderr)
    # 兜底：非法枚举值拉回默认
    if cfg.get("mode") not in MODES:
        cfg["mode"] = DEFAULTS["mode"]
    if cfg.get("backend") not in BACKENDS:
        cfg["backend"] = DEFAULTS["backend"]
    # 兜底：数值项类型 / 范围越界拉回默认
    try:
        cfg["digits"] = max(0, min(15, int(cfg.get("digits", DEFAULTS["digits"]))))
    except (TypeError, ValueError):
        cfg["digits"] = DEFAULTS["digits"]
    try:
        cfg["max_hold"] = max(0.0, min(300.0, float(cfg.get("max_hold", DEFAULTS["max_hold"]))))
    except (TypeError, ValueError):
        cfg["max_hold"] = DEFAULTS["max_hold"]
    return cfg


def save_config(cfg: dict, path: Optional[str] = None) -> str:
    """把配置写回 JSON（临时文件 + 原子替换，避免写一半损坏），返回写入路径。"""
    p = path or default_config_path()
    # 只落盘可序列化的字段；去掉运行期临时项（如有）
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return p
