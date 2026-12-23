# -*- coding: utf-8 -*-
"""
PTTCalc 设置界面（PyQt6）。

分组：常规（贴回模式/触发词/纠错/粘贴/数值）、热键（语音键/退出键录制）、
模型（后端切换、目录浏览、就绪检测、一键下载）、开机自启动。

界面只负责收集与展示；配置落盘与服务重启由 daemon 侧的槽函数完成。
保存时发出 saved(新配置, 需重启生效的键列表)。
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QProgressBar, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

import autostart
import config_store
import model_manager

# 保存后需要重建热键监听 / 识别器才生效的项
RESTART_KEYS = {
    "hotkey", "result_hotkey", "exit_hotkey", "hold_mode", "hold_delay",
    "backend", "sherpa_model_dir", "vosk_model",
    "num_threads", "use_itn", "hotwords_file", "hotwords_score",
    "whisper_model", "whisper_compute_type", "whisper_prompt", "language",
}

# ---- 热键录制：直接产出 pynput spec，绕开 QKeySequenceEdit 的输入法/焦点问题 ----
# 功能键严格区分左右；裸名（ctrl/shift/alt/cmd）仅用于兼容旧配置
_MOD_ORDER = (
    "ctrl_l", "ctrl_r", "shift_l", "shift_r", "alt_l", "alt_r", "cmd_l", "cmd_r",
    "ctrl", "shift", "alt", "cmd",
)
_MOD_KEY_LABELS = {
    "ctrl_l": "左 Ctrl", "ctrl_r": "右 Ctrl", "ctrl": "Ctrl",
    "shift_l": "左 Shift", "shift_r": "右 Shift", "shift": "Shift",
    "alt_l": "左 Alt", "alt_r": "右 Alt", "alt": "Alt",
    "cmd_l": "左 Win", "cmd_r": "右 Win", "cmd": "Win",
}
_MOD_LABELS = _MOD_KEY_LABELS
# Windows 原生虚拟键码：区分左右修饰键
_NATIVE_VK_SIDE = {
    0xA2: "ctrl_l", 0xA3: "ctrl_r",
    0xA0: "shift_l", 0xA1: "shift_r",
    0xA4: "alt_l", 0xA5: "alt_r",
    0x5B: "cmd_l", 0x5C: "cmd_r",
}
# 通用修饰键码 -> (左专用 VK, 右专用 VK, 左名, 右名)
# Qt 在部分键盘/输入法下只给通用 VK(0x10/0x11/0x12)，不给 0xA0~0xA5，
# 此时用左右专用键的异步按键状态反查当前按下的是哪一侧。
_GENERIC_VK_SIDE = {
    0x11: (0xA2, 0xA3, "ctrl_l", "ctrl_r"),
    0x10: (0xA0, 0xA1, "shift_l", "shift_r"),
    0x12: (0xA4, 0xA5, "alt_l", "alt_r"),
}
# 右 Alt(AltGr) 可能改变 event.text()，标点优先按原生虚拟键码识别
_NATIVE_VK_PUNCT = {
    0xBC: ",", 0xBE: ".", 0xBF: "/", 0xBA: ";", 0xBB: "=",
    0xBD: "-", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
}
_SPECIAL_KEYS = {
    Qt.Key.Key_Space: "space",
    Qt.Key.Key_Tab: "tab",
    Qt.Key.Key_Return: "enter",
    Qt.Key.Key_Enter: "enter",
    Qt.Key.Key_Backspace: "backspace",
    Qt.Key.Key_Delete: "delete",
    Qt.Key.Key_Insert: "insert",
    Qt.Key.Key_Up: "up",
    Qt.Key.Key_Down: "down",
    Qt.Key.Key_Left: "left",
    Qt.Key.Key_Right: "right",
    Qt.Key.Key_Home: "home",
    Qt.Key.Key_End: "end",
    Qt.Key.Key_PageUp: "pageup",
    Qt.Key.Key_PageDown: "pagedown",
    Qt.Key.Key_CapsLock: "caps_lock",
    Qt.Key.Key_NumLock: "num_lock",
    Qt.Key.Key_ScrollLock: "scroll_lock",
    Qt.Key.Key_Print: "print_screen",
}
_MOD_KEY_NAMES = {
    Qt.Key.Key_Control: "ctrl",
    Qt.Key.Key_Shift: "shift",
    Qt.Key.Key_Alt: "alt",
    Qt.Key.Key_Meta: "cmd",
}
_MOD_FLAGS = (
    ("ctrl", Qt.KeyboardModifier.ControlModifier),
    ("shift", Qt.KeyboardModifier.ShiftModifier),
    ("alt", Qt.KeyboardModifier.AltModifier),
    ("cmd", Qt.KeyboardModifier.MetaModifier),
)


def spec_to_label(spec: Optional[str]) -> str:
    """pynput spec（alt_r+, / ctrl+space / f2）转界面显示文本（右 Alt + , / Ctrl + Space / F2）。"""
    if not spec:
        return ""
    parts = [p.strip().lower() for p in str(spec).lower().split("+") if p.strip()]
    out = []
    for p in parts:
        if p in _MOD_LABELS:
            out.append(_MOD_LABELS[p])
        elif len(p) >= 2 and p[0] == "f" and p[1:].isdigit():
            out.append(p.upper())
        elif len(p) == 1 and p.isalnum():
            out.append(p.upper())
        else:
            out.append(p)
    return " + ".join(out)


def _side_from_generic_vk(generic_vk: int) -> str:
    """通用修饰键码下，用异步按键状态反查当前按下的左/右专用键。

    仅 Windows 有效；查不到两侧状态时返回空串，由调用方回退裸名。
    """
    info = _GENERIC_VK_SIDE.get(generic_vk)
    if not info:
        return ""
    left_vk, right_vk, left_name, right_name = info
    try:
        import ctypes
        get_state = ctypes.windll.user32.GetAsyncKeyState
        if get_state(right_vk) & 0x8000:
            return right_name
        if get_state(left_vk) & 0x8000:
            return left_name
    except Exception:
        return ""
    return ""


def _mod_name(key: int, event: Optional[QKeyEvent]) -> str:
    """修饰键名：Windows 下优先原生专用码，通用码再用异步状态反查左右。"""
    if event is not None:
        vk = event.nativeVirtualKey()
        if vk in _NATIVE_VK_SIDE:
            return _NATIVE_VK_SIDE[vk]
        side = _side_from_generic_vk(vk)
        if side:
            return side
    return _MOD_KEY_NAMES.get(key, "")


def _key_base_name(event: QKeyEvent) -> Optional[str]:
    """非修饰键名（不含修饰键）；纯修饰键返回 None。"""
    key = event.key()
    if key in _MOD_KEY_NAMES:
        return None
    if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F35:
        return f"f{key - Qt.Key.Key_F1 + 1}"
    if key in _SPECIAL_KEYS:
        return _SPECIAL_KEYS[key]
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        return chr(key).lower()
    if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        return chr(key)
    vk = event.nativeVirtualKey()
    if vk in _NATIVE_VK_PUNCT:
        return _NATIVE_VK_PUNCT[vk]
    text = event.text()
    if len(text) == 1 and text.isprintable() and text.isascii():
        return text.lower()
    return None


class HotkeyEdit(QLineEdit):
    """点击后直接按键盘录制快捷键，禁用输入法，输出 daemon 可直接使用的 spec。"""

    specChanged = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._spec = ""
        self._recording = False
        # 录制期间按下的修饰键：_pending_mods 累积总集合，_held_mods 跟踪仍按住的键
        self._pending_mods: set[str] = set()
        self._held_mods: set[str] = set()
        self.setReadOnly(True)
        self.setPlaceholderText("点击此处后按键盘录制…")
        # 关键：关闭输入法，避免中文输入状态下按键被 IME 吃掉
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def spec(self) -> str:
        return self._spec

    def set_spec(self, spec: Optional[str]) -> None:
        self._spec = str(spec or "").strip().lower()
        self._recording = False
        self._pending_mods.clear()
        self._held_mods.clear()
        self.setText(spec_to_label(self._spec))
        self.setPlaceholderText("点击此处后按键盘录制…")

    def clear_spec(self) -> None:
        self.set_spec("")
        self.specChanged.emit("")

    def _begin_recording(self) -> None:
        self._recording = True
        self._pending_mods.clear()
        self._held_mods.clear()
        self.setText("")
        self.setPlaceholderText("请按下要录制的快捷键…（Esc 清空）")

    def _finish(self, spec: str) -> None:
        self._spec = spec
        self._recording = False
        self._pending_mods.clear()
        self._held_mods.clear()
        self.setText(spec_to_label(spec))
        self.setPlaceholderText("点击此处后按键盘录制…")
        self.specChanged.emit(spec)

    def mousePressEvent(self, event):
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._begin_recording()
        super().mousePressEvent(event)

    def focusInEvent(self, event):
        self._begin_recording()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._recording = False
        self._pending_mods.clear()
        self._held_mods.clear()
        self.setText(spec_to_label(self._spec))
        self.setPlaceholderText("点击此处后按键盘录制…")
        super().focusOutEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        if not self._recording:
            self._begin_recording()
        key = event.key()
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self._pending_mods.clear()
            self._held_mods.clear()
            self.clear_spec()
            return
        if key in _MOD_KEY_NAMES:
            # 修饰键：既可作为组合键前缀，也可以松开即录成单个/纯修饰组合热键
            mods = set(self._pending_mods)
            for m in list(mods):
                base = m.split("_")[0]
                flag = dict(_MOD_FLAGS).get(base)
                if flag is None or not (event.modifiers() & flag):
                    mods.discard(m)
            for generic, flag in _MOD_FLAGS:
                if event.modifiers() & flag and not any(m.startswith(generic) for m in mods):
                    mods.add(generic)
            specific = _mod_name(key, event)
            if specific:
                mods = {m for m in mods if m != specific.split("_")[0]}
                mods.add(specific)
                # Windows 按右 Alt(AltGr) 会附带一个虚拟 Ctrl，录制时剔除，
                # 否则会录成 ctrl+alt_r+, 而运行时该虚拟 Ctrl 被识别为注入事件，导致匹配失败
                if specific == "alt_r":
                    mods.discard("ctrl")
                    mods.discard("ctrl_l")
            self._pending_mods |= mods
            self._held_mods = mods
            label = " + ".join(_MOD_KEY_LABELS[n] for n in _MOD_ORDER if n in mods)
            self.setPlaceholderText(
                f"已按下 {label}；直接松开即录制 {label}，或继续按其他键组成组合键…"
            )
            return
        base_name = _key_base_name(event)
        if not base_name:
            return
        mods = set(self._pending_mods)
        for generic, flag in _MOD_FLAGS:
            if event.modifiers() & flag and not any(m.startswith(generic) for m in mods):
                mods.add(generic)
        if "alt_r" in mods:
            # AltGr 的虚拟 Ctrl 不作为热键的一部分
            mods.discard("ctrl")
            mods.discard("ctrl_l")
        parts = [n for n in _MOD_ORDER if n in mods]
        parts.append(base_name)
        self._finish("+".join(parts))

    def keyReleaseEvent(self, event: QKeyEvent):
        name = _mod_name(event.key(), event)
        generic = _MOD_KEY_NAMES.get(event.key())
        if self._recording and name and (name in self._held_mods or generic in self._held_mods):
            self._held_mods.discard(name)
            self._held_mods.discard(generic)
            # 所有修饰键都已松开且期间没有按其他键 -> 录成纯修饰键热键
            if not self._held_mods and self._pending_mods:
                spec = "+".join(n for n in _MOD_ORDER if n in self._pending_mods)
                if spec:
                    self._finish(spec)
            return
        super().keyReleaseEvent(event)


class DownloadWorker(QThread):
    """后台下载模型，避免阻塞界面。"""
    progress = pyqtSignal(int, int)
    done = pyqtSignal(bool, str)

    def __init__(self, backend: str, cfg: dict):
        super().__init__()
        self.backend, self.cfg = backend, cfg

    def run(self):
        ok, msg = model_manager.download_model(
            self.backend, self.cfg,
            lambda d, t: self.progress.emit(d, t),
        )
        self.done.emit(ok, msg)


class SettingsDialog(QDialog):
    """设置对话框。构造时传入当前配置（副本），保存时回传新配置。"""

    saved = pyqtSignal(dict, list)  # 新配置, 需重启生效的键

    def __init__(self, cfg: dict, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.cfg = dict(cfg)
        self._worker: Optional[DownloadWorker] = None
        self.setWindowTitle("PTTCalc 设置")
        self.setMinimumWidth(560)
        self._build_ui()
        self._load_from_cfg()

    def closeEvent(self, event):
        # 下载中关闭对话框：等待线程收尾，避免完成信号触达已销毁的控件
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(5000)
        event.accept()

    def showEvent(self, event):
        # 由托盘唤起时主动置前，避免窗口无焦点导致按键录不进去
        super().showEvent(event)
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.addTab(self._build_general(), "常规")
        tabs.addTab(self._build_hotkey(), "热键")
        tabs.addTab(self._build_model(), "模型")
        tabs.addTab(self._build_autostart(), "开机自启动")
        root.addWidget(tabs)

        # 底部按钮
        bar = QHBoxLayout()
        self.hint_label = QLabel("")
        self.hint_label.setWordWrap(True)
        bar.addWidget(self.hint_label, 1)
        btn_default = QPushButton("恢复默认")
        btn_default.clicked.connect(self._restore_defaults)
        btn_save = QPushButton("保存")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._on_save)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        bar.addWidget(btn_default)
        bar.addWidget(btn_save)
        bar.addWidget(btn_cancel)
        root.addLayout(bar)

    def _build_general(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)

        self.mode_box = QComboBox()
        for m in config_store.MODES:
            self.mode_box.addItem(config_store.MODE_LABELS[m], m)
        form.addRow("贴回内容（主热键）", self.mode_box)
        mode_note = QLabel("按住「语音输入键」按此模式贴回；按住「只出结果键」始终只贴结果。")
        mode_note.setWordWrap(True)
        form.addRow("", mode_note)

        self.trigger_edit = QLineEdit()
        self.trigger_edit.setPlaceholderText("计算")
        form.addRow("触发词", self.trigger_edit)

        self.strict_check = QCheckBox("仅识别以触发词开头的句子")
        form.addRow("", self.strict_check)

        self.correct_check = QCheckBox("封闭领域同音纠错（家→加、衣→一…）")
        form.addRow("", self.correct_check)

        self.speak_check = QCheckBox("朗读计算结果（需 pyttsx3）")
        form.addRow("", self.speak_check)

        self.restore_check = QCheckBox("粘贴后还原原剪贴板")
        form.addRow("", self.restore_check)

        self.degrees_check = QCheckBox("三角函数使用角度制（sin(30)=0.5）")
        form.addRow("", self.degrees_check)

        self.digits_spin = QSpinBox()
        self.digits_spin.setRange(0, 15)
        self.digits_spin.setSuffix(" 位")
        form.addRow("结果最大小数位", self.digits_spin)
        return page

    def _build_hotkey(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)

        self.ptt_key = HotkeyEdit()
        form.addRow("语音输入键（列公式/主模式）", self.ptt_key)

        self.result_key = HotkeyEdit()
        form.addRow("只出结果键（按住说话）", self.result_key)

        self.exit_key = HotkeyEdit()
        form.addRow("退出服务键", self.exit_key)

        self.hold_check = QCheckBox("短按打字 / 长按语音（仅 Windows，长按不向其他软件发送按键）")
        form.addRow("", self.hold_check)

        note = QLabel(
            "点击输入框后直接按键盘录制（Esc 或 Backspace 清空），左右 Ctrl/Shift/Alt/Win 分别录制、严格区分。"
            "按住「语音输入键」按「常规」里的贴回内容输出（默认列公式 1+1=2）；"
            "按住「只出结果键」始终只贴结果 2，无需切换模式。"
            "只出结果键留空即不启用；支持单键（如 F2、Space、右 Alt）、"
            "纯修饰键组合（如 右 Ctrl+Shift）和带普通键的组合（如 右 Alt+,）。"
            "录制修饰键时直接松开即只录修饰键，继续按其他键则录组合键。\n"
            "带普通键的组合（如 右 Alt+, / . / /）按住即触发并拦下整个组合，不会输入逗号、句号或斜杠；"
            "单键（如空格）在开启「短按打字 / 长按语音」时短按照常打字、长按才触发语音且不敲键。"
        )
        note.setWordWrap(True)
        form.addRow(note)
        return page

    def _build_model(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()

        self.backend_box = QComboBox()
        for b in config_store.BACKENDS:
            self.backend_box.addItem(config_store.BACKEND_LABELS[b], b)
        self.backend_box.currentIndexChanged.connect(self._on_backend_changed)
        form.addRow("识别后端", self.backend_box)

        self.dir_edit = QLineEdit()
        self.dir_edit.setPlaceholderText("留空使用默认模型目录")
        dir_row = QHBoxLayout()
        dir_row.addWidget(self.dir_edit, 1)
        btn_browse = QPushButton("浏览…")
        btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(btn_browse)
        form.addRow("模型目录", dir_row)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        form.addRow("就绪状态", self.status_label)

        self.model_note = QLabel("")
        self.model_note.setWordWrap(True)
        form.addRow("说明", self.model_note)

        layout.addLayout(form)

        dl_row = QHBoxLayout()
        self.btn_download = QPushButton("下载所选模型")
        self.btn_download.clicked.connect(self._download)
        self.dl_progress = QProgressBar()
        self.dl_progress.setValue(0)
        dl_row.addWidget(self.btn_download, 0)
        dl_row.addWidget(self.dl_progress, 1)
        layout.addLayout(dl_row)
        layout.addStretch(1)
        return page

    def _build_autostart(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.autorun_check = QCheckBox("开机时自动后台运行 PTTCalc")
        form.addRow("", self.autorun_check)
        self.autorun_note = QLabel("")
        self.autorun_note.setWordWrap(True)
        form.addRow(self.autorun_note)

        if not autostart.is_supported():
            self.autorun_check.setEnabled(False)
            self.autorun_note.setText("开机自启动仅支持 Windows。")
        else:
            self.autorun_check.setChecked(autostart.is_enabled())
        return page

    # ------------------------------------------------------------------ 数据
    def _load_from_cfg(self):
        c = self.cfg
        self.mode_box.setCurrentIndex(self.mode_box.findData(c["mode"]))
        self.trigger_edit.setText(c.get("trigger", "计算"))
        self.strict_check.setChecked(bool(c.get("strict_trigger", True)))
        self.correct_check.setChecked(bool(c.get("domain_correct", True)))
        self.speak_check.setChecked(bool(c.get("speak_result", False)))
        self.restore_check.setChecked(bool(c.get("restore_clipboard", True)))
        self.degrees_check.setChecked(bool(c.get("degrees", True)))
        self.digits_spin.setValue(int(c.get("digits", 10)))

        self.ptt_key.set_spec(c.get("hotkey"))
        self.result_key.set_spec(c.get("result_hotkey"))
        self.exit_key.set_spec(c.get("exit_hotkey"))
        self.hold_check.setChecked(bool(c.get("hold_mode", True)))

        self.backend_box.setCurrentIndex(self.backend_box.findData(c["backend"]))
        self._on_backend_changed()

    def _current_backend(self) -> str:
        return self.backend_box.currentData()

    def _on_backend_changed(self):
        backend = self._current_backend()
        meta = model_manager.BACKEND_MODELS.get(backend)
        # 目录框按后端类型回填
        if backend in model_manager.SHERPA_BACKENDS:
            self.dir_edit.setText(self.cfg.get("sherpa_model_dir") or "")
            self.dir_edit.setPlaceholderText("留空使用默认 sherpa 模型目录")
        elif backend == "vosk":
            self.dir_edit.setText(self.cfg.get("vosk_model") or "")
            self.dir_edit.setPlaceholderText("留空使用默认 Vosk 模型目录")
        else:
            self.dir_edit.setText("")
            self.dir_edit.setPlaceholderText("该后端无需本地模型目录")
        self.dir_edit.setReadOnly(backend in ("whisper", "google", "auto"))

        if meta:
            self.model_note.setText(meta.get("note", ""))
            need_model = meta["kind"] in ("sherpa", "vosk")
            self.btn_download.setEnabled(need_model)
        else:
            self.model_note.setText("")
            self.btn_download.setEnabled(False)
        self._refresh_status()

    def _refresh_status(self):
        backend = self._current_backend()
        # 把目录框里尚未保存的路径并入临时配置，浏览后可即时反映就绪状态
        tmp = dict(self.cfg)
        directory = self.dir_edit.text().strip()
        if backend in model_manager.SHERPA_BACKENDS:
            tmp["sherpa_model_dir"] = directory or None
        elif backend == "vosk":
            tmp["vosk_model"] = directory or config_store.DEFAULTS["vosk_model"]
        ready, detail = model_manager.detect_ready(backend, tmp)
        self.status_label.setText(("✔ " if ready else "✘ ") + detail)

    def _browse_dir(self):
        directory = QFileDialog.getExistingDirectory(self, "选择模型目录",
                                                     model_manager.open_directory(self._current_backend(), self.cfg))
        if directory:
            self.dir_edit.setText(directory)
            self._refresh_status()

    def _download(self):
        backend = self._current_backend()
        if self._worker is not None and self._worker.isRunning():
            return
        self.btn_download.setEnabled(False)
        self.dl_progress.setValue(0)
        self.status_label.setText("正在下载…")
        self._worker = DownloadWorker(backend, self.cfg)
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._on_downloaded)
        self._worker.start()

    def _on_progress(self, done: int, total: int):
        if total > 0:
            self.dl_progress.setValue(int(done * 100 / total))
        else:
            self.dl_progress.setValue(0)

    def _on_downloaded(self, ok: bool, msg: str):
        self.btn_download.setEnabled(True)
        self.dl_progress.setValue(100 if ok else 0)
        self.status_label.setText(("✔ " if ok else "✘ ") + msg)
        if ok:
            QMessageBox.information(self, "模型下载", msg)
        else:
            QMessageBox.warning(self, "模型下载", msg)

    def _restore_defaults(self):
        self.cfg = dict(config_store.DEFAULTS)
        self._load_from_cfg()
        self.hint_label.setText("已恢复默认，点「保存」生效。")

    def _collect(self) -> dict:
        """把控件值收集到新配置（在当前 cfg 副本上更新）。"""
        c = dict(self.cfg)
        c["mode"] = self.mode_box.currentData()
        c["trigger"] = self.trigger_edit.text().strip() or "计算"
        c["strict_trigger"] = self.strict_check.isChecked()
        c["domain_correct"] = self.correct_check.isChecked()
        c["speak_result"] = self.speak_check.isChecked()
        c["restore_clipboard"] = self.restore_check.isChecked()
        c["degrees"] = self.degrees_check.isChecked()
        c["digits"] = self.digits_spin.value()

        c["hotkey"] = self.ptt_key.spec()
        c["result_hotkey"] = self.result_key.spec()
        c["exit_hotkey"] = self.exit_key.spec()
        c["hold_mode"] = self.hold_check.isChecked()

        backend = self._current_backend()
        c["backend"] = backend
        directory = self.dir_edit.text().strip()
        if backend in model_manager.SHERPA_BACKENDS:
            c["sherpa_model_dir"] = directory or None
        elif backend == "vosk":
            c["vosk_model"] = directory or config_store.DEFAULTS["vosk_model"]
        else:
            c["sherpa_model_dir"] = None

        # 自启动单独在槽里按系统 API 应用，这里只记意图
        c["autorun"] = self.autorun_check.isChecked()
        return c

    def _on_save(self):
        new_cfg = self._collect()
        if not new_cfg["hotkey"]:
            QMessageBox.warning(self, "设置", "语音输入快捷键不能为空。")
            return
        labels = {"hotkey": "语音输入键", "result_hotkey": "只出结果键", "exit_hotkey": "退出服务键"}
        active = [(name, frozenset(new_cfg[name].replace(" ", "").lower().split("+")))
                  for name in ("hotkey", "result_hotkey", "exit_hotkey") if new_cfg[name]]
        for i in range(len(active)):
            for j in range(i + 1, len(active)):
                a, b = active[i], active[j]
                if a[1] == b[1]:
                    QMessageBox.warning(
                        self, "设置",
                        f"{labels[a[0]]}与{labels[b[0]]}不能相同，请分别设置。",
                    )
                    return
                # 单个/纯修饰键热键可能是另一个热键的子集，会造成短键抢先触发
                if a[1] < b[1] or b[1] < a[1]:
                    short, long = (a, b) if a[1] < b[1] else (b, a)
                    QMessageBox.warning(
                        self, "设置",
                        f"{labels[short[0]]}（{spec_to_label(new_cfg[short[0]])}）包含在"
                        f"{labels[long[0]]}（{spec_to_label(new_cfg[long[0]])}）里，"
                        "按住后者会先触发前者，请避免包含关系。",
                    )
                    return
        restart_keys = [k for k in RESTART_KEYS if self.cfg.get(k) != new_cfg.get(k)]
        self.saved.emit(new_cfg, restart_keys)
        self.accept()
