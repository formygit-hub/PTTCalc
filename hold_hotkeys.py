# -*- coding: utf-8 -*-
"""
Windows 低层键盘钩子：全热键「短按打字 / 长按语音」。

为什么需要它：
    pynput 的全局监听只能读、不能拦。若把空格或 Alt 设为热键，
    按住说话时按键会照常传给微信等前台程序，敲出一串空格或误触快捷键。

工作机制：
    按下属于某个热键的键时先临时拦下，等待 hold_delay 秒：
      - 期间松开，或又按了热键之外的键 -> 判为短按，原样补发给前台，不触发录音；
      - 持续按住超过阈值            -> 判为长按，吞掉该键的后续事件并触发语音输入。
    只拦截「刚好完成热键匹配」的那个键，其余按键零延迟放行，不影响正常打字。
    程序自己模拟粘贴（Ctrl+V）注入的事件带 LLKHF_INJECTED 标志，直接放行，
    避免自我触发。
"""
from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Callable, Optional

# ctypes.wintypes 未提供 LRESULT；64 位 Windows 下 LRESULT 是指针宽度的有符号整型，
# 用 c_ssize_t 对齐（与 HWND/LPARAM 同为指针宽度）。
LRESULT = ctypes.c_ssize_t

# ---- 虚拟键码 -> 规范键名（与 settings_ui / daemon 的 spec 保持一致）----
# 功能键严格区分左右；裸名仅用于兼容旧配置（0x11/0x10/0x12 通用键）
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
_GENERIC_MODS = ("ctrl", "shift", "alt", "cmd")
_ALL_MODS = frozenset(
    _GENERIC_MODS + tuple(f"{m}_{s}" for m in _GENERIC_MODS for s in ("l", "r"))
)
_VK_MODS = {
    0x11: "ctrl", 0xA2: "ctrl_l", 0xA3: "ctrl_r",
    0x10: "shift", 0xA0: "shift_l", 0xA1: "shift_r",
    0x12: "alt", 0xA4: "alt_l", 0xA5: "alt_r",
    0x5B: "cmd_l", 0x5C: "cmd_r",
}
_VK_SPECIAL = {
    0x20: "space", 0x09: "tab", 0x0D: "enter", 0x08: "backspace",
    0x2E: "delete", 0x2D: "insert", 0x25: "left", 0x26: "up",
    0x27: "right", 0x28: "down", 0x24: "home", 0x23: "end",
    0x21: "pageup", 0x22: "pagedown", 0x14: "caps_lock",
    0x90: "num_lock", 0x91: "scroll_lock", 0x2C: "print_screen",
    # 标点键（与 settings_ui 的 event.text() 保持一致）
    0xBC: ",", 0xBE: ".", 0xBF: "/", 0xBA: ";", 0xBB: "=",
    0xBD: "-", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
}


def vk_to_name(vk: int, scan: int = 0, flags: int = 0) -> Optional[str]:
    """Windows 虚拟键码 -> 配置里的按键名；严格区分左右修饰键。

    低层键盘钩子对左右修饰键可能报专用键码（0xA4/0xA5），也可能报通用键码
    （0x10/0x11/0x12）+ 扩展标志/扫描码，这里统一归一化，避免右 Alt 匹配失败。
    """
    extended = bool(flags & LLKHF_EXTENDED)
    if vk == 0x12:  # VK_MENU：左右 Alt 扫描码同为 0x38，靠扩展标志区分
        return "alt_r" if extended else "alt_l"
    if vk == 0x10:  # VK_SHIFT
        return "shift_r" if (scan == 0x36 or (extended and scan != 0x2A)) else "shift_l"
    if vk == 0x11:  # VK_CONTROL
        return "ctrl_r" if extended else "ctrl_l"
    if vk in _VK_MODS:
        return _VK_MODS[vk]
    if 0x70 <= vk <= 0x91:
        return f"f{vk - 0x70 + 1}"
    if 0x41 <= vk <= 0x5A:
        return chr(vk).lower()
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    return _VK_SPECIAL.get(vk)


def base_name(name: Optional[str]) -> Optional[str]:
    """alt_r -> alt；非左右修饰键原样返回。"""
    if not name:
        return None
    for mod in _GENERIC_MODS:
        if name in (mod + "_l", mod + "_r"):
            return mod
    return name


def key_in_binding(name: Optional[str], binding: frozenset[str]) -> bool:
    """判断一个键是否属于某个热键绑定（兼容具体侧名与裸名两种写法）。"""
    if name is None:
        return False
    return name in binding or base_name(name) in binding


def pressed_names(name: Optional[str]) -> tuple[str, ...]:
    """一个物理按键同时记录具体侧名与裸名，便于兼容旧格式配置。"""
    if name is None:
        return ()
    b = base_name(name)
    return (name, b) if b != name else (name,)


def parse_hotkey(spec: Optional[str]) -> frozenset[str]:
    if not spec:
        return frozenset()
    return frozenset(
        p.strip().lower() for p in str(spec).lower().replace(" ", "").split("+") if p.strip()
    )


def _expand_sides(keys: frozenset[str]) -> list[frozenset[str]]:
    expanded: list[frozenset[str]] = [frozenset()]
    for k in sorted(keys):
        if k in _GENERIC_MODS:
            expanded = [v | {k + "_l"} for v in expanded] + [v | {k + "_r"} for v in expanded]
        else:
            expanded = [v | {k} for v in expanded]
    return expanded


def expand_variants(keys: frozenset[str]) -> list[frozenset[str]]:
    """裸修饰键兼容左右两侧；alt_r 严格只认右 Alt。

    历史配置若把 AltGr 附带的虚拟 Ctrl 一并录进来（ctrl+alt_r+, 等），
    额外生成剥离虚拟 Ctrl 后的变体，确保运行时能匹配，用户不必重录。
    """
    variants: list[frozenset[str]] = [frozenset(keys)]  # 保留裸名，兼容非 Win32 事件源
    variants.extend(_expand_sides(keys))
    if "alt_r" in keys and ({"ctrl", "ctrl_l"} & keys):
        stripped = frozenset(k for k in keys if k not in ("ctrl", "ctrl_l"))
        variants.append(stripped)
        variants.extend(_expand_sides(stripped))
    # 去重并保持顺序
    seen: set[frozenset[str]] = set()
    out: list[frozenset[str]] = []
    for v in variants:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


@dataclass
class _Pending:
    binding: frozenset[str]
    mode: Optional[str]
    is_exit: bool
    intercepted: list[tuple[int, int, int, Optional[str]]] = field(default_factory=list)
    timer: Optional[threading.Timer] = None


class HoldHotkeys:
    """长短按热键状态机 + Windows 低层钩子。接口与 daemon.PTTHotkeys 一致。"""

    def __init__(self, on_start: Callable, on_stop: Callable, on_exit: Callable, cfg: dict):
        self.on_start, self.on_stop, self.on_exit = on_start, on_stop, on_exit
        self.ptt = parse_hotkey(cfg.get("hotkey"))
        self.result_ptt = parse_hotkey(cfg.get("result_hotkey"))
        self.exit = parse_hotkey(cfg.get("exit_hotkey"))
        self.hold_delay = max(0.10, min(1.0, float(cfg.get("hold_delay", 0.20))))

        self.bindings: list[tuple[frozenset[str], Optional[str]]] = []
        if self.ptt:
            self.bindings.append((self.ptt, None))
        if self.result_ptt and self.result_ptt != self.ptt:
            self.bindings.append((self.result_ptt, "result"))
        self._exit_variants = expand_variants(self.exit) if self.exit else []
        self._binding_variants = [
            (expand_variants(keys), mode) for keys, mode in self.bindings
        ]

        self._lock = threading.RLock()
        self.pressed: set[str] = set()
        self._pending: Optional[_Pending] = None
        self._replay_up: dict[Optional[str], tuple[int, int, int]] = {}
        self.active = False
        self.active_binding: Optional[frozenset[str]] = None
        self.active_mode: Optional[str] = None
        # 最长按住兜底（秒）：松开事件丢失/钩子异常时，到时强制结束录音，
        # 避免麦克风一直占用。0 表示禁用兜底。
        self.max_hold = max(0.0, float(cfg.get("max_hold", 30.0)))
        self._watchdog: Optional[threading.Timer] = None
        self.backend = None

    # ---------- 激活 / 收束（统一维护看门狗，避免重复 start/stop）----------
    def _activate(self, keys: frozenset[str], mode: Optional[str], is_exit: bool) -> None:
        self.active = True
        self.active_binding = keys
        self.active_mode = None if is_exit else mode
        self._arm_watchdog()
        if is_exit:
            self.on_exit()
        else:
            self.on_start()

    def _deactivate(self) -> None:
        self.active = False
        self.active_binding = None
        self.active_mode = None
        self._disarm_watchdog()

    def _arm_watchdog(self) -> None:
        self._disarm_watchdog()
        if self.max_hold <= 0:
            return
        self._watchdog = threading.Timer(self.max_hold, self._on_watchdog)
        self._watchdog.daemon = True
        self._watchdog.start()

    def _disarm_watchdog(self) -> None:
        if self._watchdog is not None:
            self._watchdog.cancel()
            self._watchdog = None

    def _on_watchdog(self) -> None:
        with self._lock:
            if not self.active:
                return
            binding = self.active_binding
            self._deactivate()
            # 看门狗只兜底收束录音；退出键被看门狗触发不重复调 on_exit
            if binding is not None:
                self.on_stop()

    # ---------- 补发被临时拦下的按键（仅 Windows 实际发送）----------
    def _send_key(self, vk: int, scan: int, flags: int, up: bool) -> None:
        try:
            user32 = ctypes.windll.user32
            user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE,
                                           wintypes.DWORD, ctypes.c_size_t]
            user32.keybd_event.restype = None
            ext = 0x0001 if (flags & 0x01) else 0  # LLKHF_EXTENDED
            keyup = 0x0002 if up else 0            # KEYEVENTF_KEYUP
            user32.keybd_event(vk & 0xFF, scan & 0xFF, ext | keyup, 0)
        except Exception:
            pass  # 非 Windows / 无桌面环境：测试时由外部替换本方法

    # ---------- 状态机（可独立测试，不依赖 Win32）----------
    def handle_key(self, vk: int, scan: int, is_up: bool,
                   injected: bool = False, flags: int = 0) -> bool:
        """返回 True 表示拦截该事件，不传给前台窗口。"""
        if injected:
            return False
        with self._lock:
            name = vk_to_name(vk, scan, flags)
            ev = (vk, scan, flags)

            if is_up:
                for n in pressed_names(name):
                    self.pressed.discard(n)
                # 之前短按补发过 down，这里补发 up 并吞掉原始 up
                if name in self._replay_up:
                    r_vk, r_scan, r_flags = self._replay_up.pop(name)
                    self._send_key(r_vk, r_scan, r_flags, True)
                    return True
                # 长按激活中：吞掉热键内按键的松开，绑定所需按键一旦不全在
                # 按住集合里即结束录音。不再要求"松开的键必须属于绑定"——
                # 松开键侧名漂移（如右 Alt 松开被报成通用左 Alt）时也能正常停止，
                # 避免 active 挂住、麦克风不释放。
                if self.active:
                    if not self.active_binding.issubset(self.pressed):
                        self._deactivate()
                        self.on_stop()
                    return True
                # 等待长按判定中：热键全松开 -> 短按，补发 down+up
                if self._pending is not None:
                    if self._pending.binding.issubset(self.pressed):
                        return True
                    pending = self._pending
                    self._cancel_pending()
                    for r_vk, r_scan, r_flags, _ in pending.intercepted:
                        self._send_key(r_vk, r_scan, r_flags, False)
                        self._send_key(r_vk, r_scan, r_flags, True)
                    return True
                return False

            # ---- keydown ----
            for n in pressed_names(name):
                self.pressed.add(n)
            if self.active:
                return key_in_binding(name, self.active_binding)
            if self._pending is not None:
                if key_in_binding(name, self._pending.binding):
                    return True  # 吞掉热键内的自动重复按下
                # 按了热键之外的键：短按组合，补发被拦的 down，放行当前键
                pending = self._pending
                self._cancel_pending()
                for r_vk, r_scan, r_flags, r_name in pending.intercepted:
                    self._send_key(r_vk, r_scan, r_flags, False)
                    self._replay_up[r_name] = (r_vk, r_scan, r_flags)
                return False

            matched = None
            for variant in self._exit_variants:
                if variant.issubset(self.pressed):
                    matched = (variant, None, True)
                    break
            if matched is None:
                for variants, mode in self._binding_variants:
                    for variant in variants:
                        if variant.issubset(self.pressed):
                            matched = (variant, mode, False)
                            break
                    if matched is not None:
                        break
            if matched is None:
                return False
            keys, mode, is_exit = matched
            # 「修饰键 + 普通键」组合（如 右 Alt+, / . / /）是专用热键：
            # 按住即触发并拦下整个组合，绝不补发成逗号/句号/斜杠等打字输入
            if len(keys) > 1 and (keys - _ALL_MODS):
                self._activate(keys, mode, is_exit)
                return True
            self._start_pending(keys, mode, is_exit, ev, name)
            return True

    def _start_pending(self, keys: frozenset[str], mode: Optional[str],
                       is_exit: bool, ev: tuple[int, int, int], name: Optional[str]) -> None:
        timer = threading.Timer(self.hold_delay, self._on_hold_timeout,
                                args=(keys, mode, is_exit))
        timer.daemon = True
        self._pending = _Pending(
            binding=keys, mode=mode, is_exit=is_exit,
            intercepted=[(ev[0], ev[1], ev[2], name)], timer=timer,
        )
        timer.start()

    def _cancel_pending(self) -> None:
        p = self._pending
        if p is None:
            return
        if p.timer is not None:
            p.timer.cancel()
        self._pending = None

    def _on_hold_timeout(self, keys: frozenset[str], mode: Optional[str], is_exit: bool) -> None:
        with self._lock:
            p = self._pending
            if p is None or p.binding != keys or p.is_exit != is_exit:
                return
            if not keys.issubset(self.pressed):
                return
            self._pending = None
            if is_exit:
                # 沿用激活态吞掉自动重复按键，避免长按期间反复触发退出
                self._activate(keys, None, True)
            else:
                self._activate(keys, mode, False)

    def start(self):
        self.backend = _WinHookBackend(self.handle_key)
        self.backend.start()
        return self.backend

    def stop(self) -> None:
        with self._lock:
            self._cancel_pending()
            self.pressed.clear()
            self._replay_up.clear()
            self._deactivate()
        if self.backend is not None:
            self.backend.stop()
            self.backend = None


# ------------------------------------------------------------------ Win32 钩子
WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_QUIT = 0x0012
LLKHF_INJECTED = 0x10


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", wintypes.WPARAM),
    ]


class _WinHookBackend:
    """在独立线程安装 WH_KEYBOARD_LL 并跑消息循环，避免阻塞 Qt 主线程。"""

    def __init__(self, handler: Callable):
        self.handler = handler
        self._thread: Optional[threading.Thread] = None
        self._hook = None
        self._proc = None
        self._running = threading.Event()
        self._installed = threading.Event()
        self._error: Optional[Exception] = None

    def start(self) -> None:
        self._running.set()
        self._thread = threading.Thread(target=self._run, daemon=True, name="PTTCalcKeyHook")
        self._thread.start()
        # LL 钩子安装通常瞬时完成；给 5 秒余量，并在超时时报出线程是否仍存活，
        # 避免笼统的"安装超时"掩盖真正卡点（权限/被输入法或杀软拦截/线程卡住）。
        if not self._installed.wait(timeout=5):
            alive = self._thread.is_alive() if self._thread else False
            raise RuntimeError(f"键盘钩子安装超时（钩子线程仍存活={alive}）")
        if self._error is not None:
            raise self._error

    def _run(self) -> None:
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            # 64 位 Windows 必须显式声明句柄/LRESULT 类型，否则会被默认 c_int 截断
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p,
                                                 wintypes.HMODULE, wintypes.DWORD]
            user32.SetWindowsHookExW.restype = wintypes.HHOOK
            user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int,
                                              wintypes.WPARAM, wintypes.LPARAM]
            user32.CallNextHookEx.restype = LRESULT
            user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
            user32.UnhookWindowsHookEx.restype = wintypes.BOOL
            user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                           wintypes.UINT, wintypes.UINT]
            user32.GetMessageW.restype = LRESULT
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wintypes.HMODULE
            kernel32.GetLastError.restype = wintypes.DWORD
            HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int,
                                          wintypes.WPARAM, wintypes.LPARAM)
        except Exception as e:
            # 初始化阶段失败也要回传错误并置位事件，避免主线程干等成"安装超时"
            self._error = e
            logging.error("键盘钩子线程初始化失败：%s", e)
            self._installed.set()
            return

        def hook_proc(nCode, wParam, lParam):
            if nCode >= 0 and wParam in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                try:
                    data = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    is_up = wParam in (WM_KEYUP, WM_SYSKEYUP)
                    injected = bool(data.flags & LLKHF_INJECTED)
                    if self.handler(data.vkCode, data.scanCode, is_up, injected, data.flags):
                        return 1
                except Exception:
                    pass  # 钩子绝不能把异常抛给系统，否则可能影响键盘
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        try:
            self._proc = HOOKPROC(hook_proc)
            # WH_KEYBOARD_LL 是全局低层钩子，hMod 传 NULL 即可，不需要模块句柄；
            # 传 GetModuleHandleW 在部分冻结/打包环境下反而可能导致安装失败。
            self._hook = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._proc, None, 0
            )
            if not self._hook:
                err = kernel32.GetLastError()
                raise OSError(f"SetWindowsHookExW 返回空句柄，Win32 错误码 {err}")
            logging.info("键盘钩子安装成功（WH_KEYBOARD_LL）")
        except Exception as e:
            self._error = e
            logging.error("键盘钩子安装失败：%s", e)
            self._installed.set()
            return

        self._installed.set()
        msg = wintypes.MSG()
        while self._running.is_set():
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    def stop(self) -> None:
        self._running.clear()
        if self._thread is not None and self._thread.is_alive():
            try:
                post = ctypes.windll.user32.PostThreadMessageW
                post.argtypes = [wintypes.DWORD, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM]
                post.restype = wintypes.BOOL
                post(self._thread.ident, WM_QUIT, 0, 0)
            except Exception:
                pass
            self._thread.join(timeout=2)
        self._thread = None
