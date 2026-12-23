# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 打包配置（Windows，onedir 目录版）。

用法（在 Windows 项目目录下）：
    pyinstaller --noconfirm --clean PTTCalc.spec

产物：dist\\PTTCalc\\PTTCalc.exe
模型随附在 exe 旁的 models\\ 目录（由 build_exe.bat 打包后复制进产物），
不打进 exe/pyz，体积可控、可单独替换；程序路径基准为 exe 所在目录。
"""
import os

block_cipher = None

# 随程序分发的只读资源（示例配置、说明文档）
datas = [
    ("config.example.json", "."),
    ("README.md", "."),
]

# 可选后端依赖：即便当前未安装也列入 hiddenimports，打包环境装齐后可被识别
hiddenimports = [
    "sherpa_onnx", "vosk", "faster_whisper",
    "speech_recognition", "pyttsx3", "numpy",
]

a = Analysis(
    ["daemon.py"],
    pathex=[os.path.abspath(".")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["PyQt5", "PySide2", "PySide6"],  # 本程序只用 PyQt6，排除其它 Qt 绑定避免多绑定冲突
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PTTCalc",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # 无黑框窗口
    icon=None,              # 如需图标放 assets/app.ico 后改为 "assets/app.ico"
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="PTTCalc",
)
