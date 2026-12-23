# -*- coding: utf-8 -*-
"""结果输出：剪贴板 + 模拟粘贴到当前焦点窗口，可选语音朗读。"""
from __future__ import annotations

import platform
import subprocess

__all__ = ["copy_to_clipboard", "paste_text", "speak", "platform_name"]


def platform_name() -> str:
    return platform.system()


def copy_to_clipboard(text: str) -> bool:
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:
        pass
    # 退化：系统命令
    try:
        sysname = platform.system()
        if sysname == "Darwin":
            subprocess.run(["pbcopy"], input=text.encode(), check=True)
        elif sysname == "Windows":
            subprocess.run(["clip"], input=text.encode("gbk", errors="ignore"), check=True,
                           shell=True)
        else:
            subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), check=True)
        return True
    except Exception:
        return False


def paste_text(text: str) -> tuple[bool, str]:
    """返回 (是否成功贴回, 说明)。剪贴板始终会写入，方便手动 Ctrl+V。"""
    copied = copy_to_clipboard(text)
    try:
        from pynput.keyboard import Controller, Key
        kb = Controller()
        mod = Key.cmd if platform.system() == "Darwin" else Key.ctrl
        with kb.pressed(mod):
            kb.tap("v")
        return True, "已贴回当前窗口"
    except Exception as e:
        if copied:
            return False, f"剪贴板已就绪，请手动 Ctrl+V / Cmd+V 粘贴（{type(e).__name__}）"
        return False, f"剪贴板不可用，结果：{text}（{type(e).__name__}）"


def speak(text: str) -> bool:
    try:
        import pyttsx3
        engine = pyttsx3.init()
        engine.say(text)
        engine.runAndWait()
        return True
    except Exception:
        return False
