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

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit, QMessageBox,
    QProgressBar, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

import autostart
import config_store
import model_manager

# 保存后需要重建热键监听 / 识别器才生效的项
RESTART_KEYS = {
    "hotkey", "exit_hotkey", "backend", "sherpa_model_dir", "vosk_model",
    "num_threads", "use_itn", "hotwords_file", "hotwords_score",
    "whisper_model", "whisper_compute_type", "whisper_prompt", "language",
}

# ---- 热键格式互转：pynput spec  <->  QKeySequence 文本 ---------------------
_SPEC_TO_SEQ = {"ctrl": "Ctrl", "shift": "Shift", "alt": "Alt", "cmd": "Ctrl", "space": "Space"}
_SEQ_TO_SPEC = {"ctrl": "ctrl", "shift": "shift", "alt": "alt", "space": "space"}


def spec_to_sequence(spec: Optional[str]) -> str:
    """pynput 风格 spec（ctrl+space / f2）转 QKeySequence 文本（Ctrl+Space / F2）。"""
    if not spec:
        return ""
    out = []
    for p in str(spec).lower().split("+"):
        if p in _SPEC_TO_SEQ:
            out.append(_SPEC_TO_SEQ[p])
        elif p == "ctrl_r":
            out.append("Ctrl")
        elif len(p) >= 2 and p[0] == "f" and p[1:].isdigit():
            out.append(p.upper())
        else:
            out.append(p.capitalize())
    return "+".join(out)


def sequence_to_spec(seq: Optional[str]) -> str:
    """QKeySequence 文本转回 pynput spec。"""
    if not seq:
        return ""
    out = []
    for p in str(seq).split("+"):
        low = p.lower()
        out.append(_SEQ_TO_SPEC.get(low, low))
    return "+".join(out)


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
        form.addRow("贴回内容", self.mode_box)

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

        self.ptt_key = QKeySequenceEdit()
        form.addRow("语音输入键（按住说话）", self.ptt_key)

        self.exit_key = QKeySequenceEdit()
        form.addRow("退出服务键", self.exit_key)

        note = QLabel("单键如 F2：按住开始、松开结束；组合键如 Ctrl+Space：按一下开始、再按结束。")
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

        self.ptt_key.setKeySequence(QKeySequence(spec_to_sequence(c.get("hotkey"))))
        self.exit_key.setKeySequence(QKeySequence(spec_to_sequence(c.get("exit_hotkey"))))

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

        c["hotkey"] = sequence_to_spec(self.ptt_key.keySequence().toString())
        c["exit_hotkey"] = sequence_to_spec(self.exit_key.keySequence().toString())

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
        ptt = new_cfg["hotkey"].replace(" ", "").lower()
        exit_key = new_cfg["exit_hotkey"].replace(" ", "").lower()
        if exit_key and ptt == exit_key:
            QMessageBox.warning(self, "设置", "语音输入键与退出服务键不能相同，请分别设置。")
            return
        restart_keys = [k for k in RESTART_KEYS if self.cfg.get(k) != new_cfg.get(k)]
        self.saved.emit(new_cfg, restart_keys)
        self.accept()
