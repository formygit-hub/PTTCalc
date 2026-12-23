# -*- coding: utf-8 -*-
"""
开机自启动管理（仅 Windows 写注册表；其它平台给出明确提示，不做静默失败）。

注册表位置（当前用户，无需管理员）：
    HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
    值名 PTTCalc，值为启动命令。

打包后指向 exe 自身；开发态指向 pythonw.exe + daemon.py（无黑框）。
"""
from __future__ import annotations

import os
import platform
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "PTTCalc"


def is_supported() -> bool:
    """是否支持开机自启动（当前仅 Windows）。"""
    return platform.system() == "Windows"


def _launch_command() -> str:
    """构造开机要执行的命令字符串。"""
    if getattr(sys, "frozen", False):
        # 打包后的 exe：直接运行自身路径
        return f'"{os.path.abspath(sys.executable)}"'
    # 开发态：用 pythonw 无窗口运行 daemon.py
    py_dir = os.path.dirname(sys.executable)
    pythonw = os.path.join(py_dir, "pythonw.exe")
    if not os.path.isfile(pythonw):
        pythonw = sys.executable  # 回退（Linux/macOS 仅提示用）
    daemon_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "daemon.py")
    return f'"{pythonw}" "{daemon_py}"'


def _reg():
    import winreg  # Windows 标准库，延迟导入以便非 Windows 也能加载本模块
    return winreg


def is_enabled() -> bool:
    """查询自启动是否已注册。非 Windows 返回 False。"""
    if not is_supported():
        return False
    try:
        winreg = _reg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, VALUE_NAME)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def enable() -> tuple[bool, str]:
    """写入注册表启用自启动。返回 (是否成功, 说明)。"""
    if not is_supported():
        return False, "当前系统不支持开机自启动（仅 Windows）"
    try:
        winreg = _reg()
        cmd = _launch_command()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, cmd)
        return True, "已加入开机自启动"
    except OSError as e:
        return False, f"写入注册表失败：{e}"


def disable() -> tuple[bool, str]:
    """从注册表移除自启动。返回 (是否成功, 说明)。"""
    if not is_supported():
        return False, "当前系统不支持开机自启动（仅 Windows）"
    try:
        winreg = _reg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE_NAME)
        return True, "已取消开机自启动"
    except FileNotFoundError:
        return True, "原本就未启用"
    except OSError as e:
        return False, f"删除注册表项失败：{e}"


def apply(enabled: bool) -> tuple[bool, str]:
    """按开关状态统一应用。"""
    return enable() if enabled else disable()
