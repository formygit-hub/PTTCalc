# -*- coding: utf-8 -*-
"""
系统托盘：右下角常驻图标，右键菜单「设置 / 重启服务 / 退出」。

托盘本身不做业务，只通过信号把动作交给 daemon 主流程。
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget
from PyQt6.QtCore import QObject, pyqtSignal


class TrayController(QObject):
    open_settings = pyqtSignal()
    restart_service = pyqtSignal()
    quit_app = pyqtSignal()

    def __init__(self, app: QApplication, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.app = app
        self.tray = QSystemTrayIcon(self._default_icon(), parent)
        self.tray.setToolTip("PTTCalc 语音算式（按住热键说话）")

        menu = QMenu(parent)
        act_settings = QAction("设置…", menu)
        act_settings.triggered.connect(self.open_settings.emit)
        act_restart = QAction("重启服务", menu)
        act_restart.triggered.connect(self.restart_service.emit)
        menu.addSeparator()
        act_quit = QAction("退出", menu)
        act_quit.triggered.connect(self.quit_app.emit)

        menu.addAction(act_settings)
        menu.addAction(act_restart)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)

        # 双击托盘图标也打开设置
        self.tray.activated.connect(self._on_activated)

    def _default_icon(self) -> QIcon:
        style = self.app.style()
        return style.standardIcon(style.StandardPixmap.SP_MediaPlay)

    def _on_activated(self, reason):
        # DoubleClick=2 在 QSystemTrayIcon.ActivationReason 中
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_settings.emit()

    def show(self):
        self.tray.show()

    def show_message(self, title: str, msg: str):
        self.tray.showMessage(title, msg, QSystemTrayIcon.MessageIcon.Information, 2000)

    def hide(self):
        self.tray.hide()

    def shutdown(self):
        """退出服务前隐藏托盘图标，避免残留到下次登录。"""
        self.tray.hide()
        self.tray.deleteLater()
