# -*- coding: utf-8 -*-
"""
PTTCalc —— 后台语音算式服务。

交互只有三步：
    按住热键  ->  说「计算一加一」
    松手      ->  本机识别 + 解析 + 求值
    自动      ->  把结果粘贴到你刚才所在的输入框

平时无窗口，仅右下角托盘图标；右键打开设置、重启服务或退出。
非「计算」开头的话一律静默忽略。
"""
from __future__ import annotations

import argparse
import logging
import platform
import queue
import re
import sys
import threading
import time
from typing import Callable, Optional

import autostart
import config_store
import hold_hotkeys
from evaluator import EvalError, evaluate, format_result
from output import copy_to_clipboard
from parser_zh import ParseError, to_expression
from recognizer import BaseRecognizer, TextRecognizer, build_recognizer

HERE = config_store.app_dir()

# 「计算一下一加一」这类口语尾巴，按长度降序匹配
_SOFT_ALIASES = ["计算一下", "计算下", "帮我计算", "请计算"]
_LOOSE_ALIASES = ["算一下", "算下", "帮我算", "算算"]
_PUNCT = "，。！？、；：,. !?~　"


def load_config(path: Optional[str] = None) -> dict:
    return config_store.load_config(path)


# ------------------------------------------------------------------ 领域纠错
# 只在「计算」开头的封闭算式领域内生效。ASR 的同音错通常是单字，
# 把几乎不可能出现在算式正文里的同音字映射回数字/运算符字，
# 比换更大的模型更对症。表刻意保守，避开「等于/多少/分之/折/次方」等结构词。
_TRIGGER_FIX = ["记算", "计蒜", "既算", "几算", "寄算", "计祘"]
_CHAR_FIX = str.maketrans({
    "衣": "一", "依": "一", "伊": "一", "医": "一",
    "山": "三", "衫": "三", "删": "三",
    "寺": "四", "饲": "四",
    "舞": "五", "午": "五", "武": "五",
    "流": "六", "留": "六", "刘": "六",
    "漆": "七", "期": "七", "欺": "七", "奇": "七", "齐": "七",
    "巴": "八", "疤": "八",
    "酒": "九", "久": "九",
    "时": "十", "实": "十", "石": "十", "识": "十",
    "灵": "零", "另": "零",
    "白": "百", "佰": "百",
    "牵": "千", "签": "千",
    "晚": "万", "玩": "万",
    "典": "点",
    "家": "加", "佳": "加", "嘉": "加",
    "简": "减", "捡": "减", "检": "减",
    "成": "乘", "城": "乘", "程": "乘", "承": "乘",
    "厨": "除", "橱": "除",
})


def repair_calc_text(text: str, cfg: dict) -> str:
    """封闭领域同音纠错；不命中触发词时原样返回，绝不改动普通语句。"""
    if not cfg.get("domain_correct", True):
        return text
    s = re.sub(r"\s+", "", text or "")
    trig = str(cfg.get("trigger", "计算"))
    aliases = [trig] + _SOFT_ALIASES
    if not cfg.get("strict_trigger", True):
        aliases += _LOOSE_ALIASES + list(cfg.get("trigger_aliases") or [])
    hit = None
    for a in sorted(set(filter(None, aliases)), key=len, reverse=True):
        if s.startswith(a):
            hit = a
            break
    if hit is None:
        for bad in _TRIGGER_FIX:
            if s.startswith(bad):
                s = trig + s[len(bad):]
                return s[:len(trig)] + s[len(trig):].translate(_CHAR_FIX)
        return text
    return s[:len(hit)] + s[len(hit):].translate(_CHAR_FIX)


# ------------------------------------------------------------------ 计算链路
def strip_trigger(text: str, cfg: dict) -> Optional[str]:
    """命中触发词则返回算式正文，否则 None（静默忽略）。"""
    s = re.sub(r"\s+", "", text or "")
    s = s.strip(_PUNCT)
    trig = str(cfg.get("trigger", "计算"))
    aliases = [trig] + _SOFT_ALIASES
    if not cfg.get("strict_trigger", True):
        aliases += _LOOSE_ALIASES + list(cfg.get("trigger_aliases") or [])
    for a in sorted(set(filter(None, aliases)), key=len, reverse=True):
        if s.startswith(a):
            body = s[len(a):].strip(_PUNCT)
            return body or None
    return None


def solve_payload(text: str, cfg: dict, already_fixed: bool = False) -> tuple[Optional[str], str]:
    """识别文本 -> (要贴回的字符串, 忽略/失败原因)。失败一律静默。"""
    if not already_fixed:
        text = repair_calc_text(text, cfg)
    body = strip_trigger(text, cfg)
    if body is None:
        return None, "未命中触发词"
    try:
        expr, _ = to_expression(body)
        value = evaluate(expr, degrees=bool(cfg.get("degrees", True)))
        digits = int(cfg.get("digits", 10))
        result = format_result(value, digits)
    except (ParseError, EvalError, ValueError, TypeError, ArithmeticError) as e:
        return None, str(e)
    except Exception as e:  # 兜底：任何意外都静默，不让 worker 线程抛未处理异常
        return None, f"{type(e).__name__}: {e}"
    mode = cfg.get("mode", "equation")
    if mode == "result":
        payload = result
    elif mode == "raw":
        payload = body
    else:
        payload = f"{expr}={result}"
    return payload, ""


def paste_silently(text: str, cfg: dict) -> tuple[bool, str]:
    """写剪贴板 + 模拟 Ctrl/Cmd+V，可选还原剪贴板。绝不创建窗口、绝不抢焦点。"""
    old = None
    if cfg.get("restore_clipboard", True):
        try:
            import pyperclip
            old = pyperclip.paste()
        except Exception:
            old = None
            logging.info("无法读取原剪贴板，本次不还原")

    if not copy_to_clipboard(text):
        return False, "剪贴板不可用"

    try:
        from pynput.keyboard import Controller, Key
        kb = Controller()
        mod = Key.cmd if platform.system() == "Darwin" else Key.ctrl
        with kb.pressed(mod):
            kb.tap("v")
    except Exception as e:
        return False, f"模拟粘贴失败：{type(e).__name__}"

    if old is not None:
        time.sleep(float(cfg.get("restore_delay", 0.3)))
        try:
            import pyperclip
            pyperclip.copy(old)
        except Exception:
            pass
    return True, "已贴回"


# ------------------------------------------------------------------ 热键
def norm_key(key) -> str:
    """pynput 键 -> 配置里的名字；左右修饰键严格区分。"""
    try:
        ch = key.char
        if ch and ch.isprintable():
            return "space" if ch == " " else ch.lower()
    except AttributeError:
        pass
    name = getattr(key, "name", None)
    if name:
        return {
            "ctrl_l": "ctrl_l", "ctrl_r": "ctrl_r",
            "shift_l": "shift_l", "shift_r": "shift_r",
            "alt_l": "alt_l", "alt_r": "alt_r", "alt_gr": "alt_r",
            "cmd_l": "cmd_l", "cmd_r": "cmd_r",
            "win_l": "cmd_l", "win_r": "cmd_r",
        }.get(name, name)
    return str(key).strip("'").lower()


def parse_hotkey(spec: Optional[str]) -> frozenset[str]:
    if not spec:
        return frozenset()
    return frozenset(
        p.strip().lower() for p in str(spec).lower().replace(" ", "").split("+") if p.strip()
    )


class PTTHotkeys:
    """按住 = 开始录音，松开 = 结束并贴回。组合键支持「全部按下 / 任一松开」。"""

    def __init__(self, on_start: Callable, on_stop: Callable, on_exit: Callable, cfg: dict):
        self.on_start, self.on_stop, self.on_exit = on_start, on_stop, on_exit
        self.ptt = parse_hotkey(cfg.get("hotkey"))
        self.result_ptt = parse_hotkey(cfg.get("result_hotkey"))
        self.exit = parse_hotkey(cfg.get("exit_hotkey"))
        # 每个按住热键绑定一个模式覆盖：None=按 cfg["mode"]，"result"=只出结果
        self.bindings: list[tuple[frozenset[str], Optional[str]]] = []
        if self.ptt:
            self.bindings.append((self.ptt, None))
        if self.result_ptt and self.result_ptt != self.ptt:
            self.bindings.append((self.result_ptt, "result"))
        # 裸修饰键兼容左右两侧；带 _l/_r 的只认对应侧
        self._exit_variants = hold_hotkeys.expand_variants(self.exit) if self.exit else []
        self._binding_variants = [
            (hold_hotkeys.expand_variants(keys), mode) for keys, mode in self.bindings
        ]
        self.pressed: set[str] = set()
        self.active = False
        self.active_binding: Optional[frozenset[str]] = None
        self.active_mode: Optional[str] = None
        # 最长按住兜底：pynput 在前台抢焦点时可能收不到松开事件，到时强制收束录音
        self.max_hold = max(0.0, float(cfg.get("max_hold", 30.0)))
        self._watchdog: Optional[threading.Timer] = None
        self.listener = None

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

    def _deactivate(self) -> None:
        self.active = False
        self.active_binding = None
        self.active_mode = None
        self._disarm_watchdog()

    def _on_watchdog(self) -> None:
        if self.active:
            self._deactivate()
            self.on_stop()

    def on_press(self, key):
        k = norm_key(key)
        self.pressed.add(k)
        for variant in self._exit_variants:
            if variant.issubset(self.pressed):
                self._deactivate()
                self.pressed.clear()
                self.on_exit()
                return
        if not self.active:
            for variants, mode in self._binding_variants:
                for variant in variants:
                    if variant.issubset(self.pressed):
                        self.active = True
                        self.active_binding = variant
                        self.active_mode = mode
                        self._arm_watchdog()
                        self.on_start()
                        return

    def on_release(self, key):
        k = norm_key(key)
        self.pressed.discard(k)
        if (self.active and self.active_binding is not None
                and not self.active_binding.issubset(self.pressed)):
            self._deactivate()
            self.on_stop()

    def start(self):
        try:
            from pynput import keyboard
        except ImportError:
            raise RuntimeError("缺少 pynput，请先 pip install -r requirements.txt")
        self.listener = keyboard.Listener(on_press=self.on_press, on_release=self.on_release)
        self.listener.daemon = True
        self.listener.start()
        return self.listener

    def stop(self):
        self._disarm_watchdog()
        if self.listener:
            self.listener.stop()


# ------------------------------------------------------------------ 服务
class Daemon:
    def __init__(self, cfg: dict, rec: BaseRecognizer, foreground: bool = False, note: str = ""):
        self.cfg, self.rec, self.foreground, self.note = cfg, rec, foreground, note
        self.q: queue.Queue = queue.Queue()
        self.running = threading.Event()
        self.running.set()
        self.worker = None
        self.hotkeys: Optional[PTTHotkeys] = None
        self.listener = None
        self.tray = None
        self._pending_mode: Optional[str] = None

    def _log_setup(self):
        handlers = [logging.FileHandler(self.cfg["log_file"], encoding="utf-8")]
        if self.foreground:
            handlers.append(logging.StreamHandler(sys.stdout))
        logging.basicConfig(
            level=logging.INFO, handlers=handlers,
            format="%(asctime)s %(levelname)s %(message)s",
            force=True,
        )

    # 热键线程只投递事件，不做任何耗时动作
    def _start(self):
        # 读取当前按住的热键对应的贴回模式（主热键=None，结果键="result"）
        mode = self.hotkeys.active_mode if self.hotkeys else None
        self.q.put(("start", mode))

    def _stop(self):
        self.q.put("stop")

    def _exit(self):
        self.q.put("exit")

    def _work(self):
        while self.running.is_set():
            ev = self.q.get()
            if ev == "exit":
                break
            if isinstance(ev, tuple) and ev[0] == "start":
                self._pending_mode = ev[1]
                try:
                    # 后台模式不需要字幕回调，识别结果在 stop() 时一次性取出
                    self.rec.start(lambda t: None)
                    logging.info("开始录音（模式=%s）", self._pending_mode or self.cfg.get("mode", "equation"))
                except Exception as e:
                    logging.error("识别启动失败：%s: %s", type(e).__name__, e)
                    self.rec = TextRecognizer()  # 后续 stop 不炸
            elif ev == "stop":
                try:
                    text = self.rec.stop()
                except Exception as e:
                    logging.error("识别结束失败：%s: %s", type(e).__name__, e)
                    self._pending_mode = None
                    continue
                self._handle(text, mode=self._pending_mode)
                self._pending_mode = None
        self.running.clear()

    def _handle(self, text: str, mode: Optional[str] = None):
        text = (text or "").strip()
        if not text:
            logging.info("识别为空，忽略")
            return
        cfg = dict(self.cfg)
        if mode:
            cfg["mode"] = mode  # 结果热键：只覆盖本次贴回模式，不改写用户配置
        fixed = repair_calc_text(text, cfg)
        logging.info("识别：%s%s", text, f" -> 纠错：{fixed}" if fixed != text else "")
        payload, reason = solve_payload(fixed, cfg, already_fixed=True)
        if payload is None:
            logging.info("忽略：%s", reason)
            return  # 静默：不弹窗、不出声、不贴任何东西
        ok, msg = paste_silently(payload, cfg)
        logging.info("%s -> %s（%s）", text, payload, msg if ok else f"失败：{msg}")
        if cfg.get("speak_result") and payload:
            from output import speak
            threading.Thread(target=speak, args=(payload,), daemon=True).start()
        if self.foreground:
            print(f"{text} -> {payload}  [{msg}]")

    # ---- 生命周期与重建 ----
    def start(self):
        self._log_setup()
        logging.info("PTTCalc 启动 | 后端=%s | 热键=%s | 结果键=%s | 退出键=%s | 系统=%s",
                     self.rec.name, self.cfg["hotkey"],
                     self.cfg.get("result_hotkey") or "(未启用)",
                     self.cfg["exit_hotkey"], platform.system())
        if self.note:
            logging.warning(self.note)
        self._restart_hotkeys()
        self.worker = threading.Thread(target=self._work, daemon=True)
        self.worker.start()

    def _restart_hotkeys(self):
        if self.hotkeys:
            self.hotkeys.stop()
        self.listener = None
        # Windows 优先使用长短按区分模式：短按照常打字，长按触发语音且不向微信等软件发送按键
        if (platform.system() == "Windows" and self.cfg.get("hold_mode", True)):
            try:
                self.hotkeys = hold_hotkeys.HoldHotkeys(
                    self._start, self._stop, self._exit, self.cfg
                )
                self.listener = self.hotkeys.start()
                logging.info("热键模式：长短按区分（短按打字 / 长按语音，阈值 %.2fs）",
                             self.hotkeys.hold_delay)
                return
            except Exception as e:
                logging.error("长短按热键不可用，回退普通监听（热键可能无法拦截输入）：%s: %s",
                              type(e).__name__, e)
                if self.hotkeys:
                    self.hotkeys.stop()
                if getattr(self, "tray", None):
                    self.tray.show_message("PTTCalc", "键盘拦截钩子启动失败，快捷键可能输入标点，请查看日志")
        self.hotkeys = PTTHotkeys(self._start, self._stop, self._exit, self.cfg)
        try:
            self.listener = self.hotkeys.start()
        except RuntimeError as e:
            logging.error("热键启动失败：%s", e)
            self.listener = None

    def _rebuild_recognizer(self):
        self._close_recognizer()
        self.rec, self.note = build_recognizer(self.cfg)
        logging.info("识别后端已重建：%s", self.rec.name)

    def _close_recognizer(self):
        try:
            if self.rec is not None:
                self.rec.close()
        except Exception as e:
            logging.warning("释放识别器失败：%s: %s", type(e).__name__, e)

    def apply_settings(self, new_cfg: dict, restart_keys: list):
        """设置对话框保存后调用：落盘、应用自启动、按需重建热键/识别器。"""
        config_store.save_config(new_cfg)
        autostart.apply(bool(new_cfg.get("autorun", False)))
        self.cfg.update(new_cfg)
        if restart_keys:
            self._rebuild_recognizer()
            self._restart_hotkeys()
            logging.info("设置已应用（重建：%s）", ", ".join(restart_keys))
        else:
            logging.info("设置已应用（即时生效）")
        if self.tray:
            self.tray.show_message("PTTCalc", "设置已保存" + ("，部分项已重启生效" if restart_keys else ""))

    def run_foreground(self):
        """无托盘 / 无显示环境的降级主循环。"""
        self.start()
        if self.foreground:
            print(f"PTTCalc 运行中：按住 {self.cfg['hotkey']} 说「计算一加一」，松手自动贴回。")
            print(f"退出：{self.cfg['exit_hotkey']} 或 Ctrl+C；日志：{self.cfg['log_file']}")
        try:
            while self.running.is_set() and (self.listener is None or self.listener.is_alive()):
                time.sleep(0.3)
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown()

    def shutdown(self):
        self.running.clear()
        if self.hotkeys:
            self.hotkeys.stop()
        self.q.put("exit")
        if self.worker:
            self.worker.join(timeout=3)
        self._close_recognizer()
        if self.tray:
            try:
                self.tray.shutdown()
            except Exception:
                pass
        logging.info("PTTCalc 已退出")


# ------------------------------------------------------------------ 自检
SELFTEST_CASES = [
    ("计算一加一", "1+1=2"),
    ("计算 1+1", "1+1=2"),
    ("计算，一加一", "1+1=2"),
    ("计算一下一加一", "1+1=2"),
    ("计算二十五加二十五", "25+25=50"),
    ("计算680加三乘以80等于多少", "680+3*80=920"),
    ("计算括号680加三回括号乘以80", "(680+3)*80=54640"),
    ("计算2500打八折再加上636", "2500*0.8+636=2636"),
    ("计算百分之八十的200", "(80/100)*200=160"),
    ("计算根号81加2的3次方", "sqrt(81)+2^3=17"),
    # ASR 同音误识别（封闭领域内纠回）
    ("计算一家一", "1+1=2"),
    ("记算衣加衣", "1+1=2"),
    ("计算二十五家二十五", "25+25=50"),
    ("计算三成八", "3*8=24"),
    ("计算时减流", "10-6=4"),
    ("计算酒千加白", "9000+100=9100"),
    # 分数与后置开方
    ("计算二分之一", "(1/2)=0.5"),
    ("计算三分之四", "(4/3)=1.3333333333"),
    ("计算九开方", "sqrt(9)=3"),
    ("计算八十一开根号", "sqrt(81)=9"),
    ("计算200的百分之十五", "200*(15/100)=30"),
]
IGNORE_CASES = ["明天开会", "一加一", "帮我打开记事本", "", "计算"]


def selftest(cfg: dict) -> int:
    ok = True
    print("--- 应贴回 ---")
    for spoken, expect in SELFTEST_CASES:
        payload, reason = solve_payload(spoken, cfg)
        good = payload == expect
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} {spoken:32s} -> {payload or reason}")
    print("--- 应静默忽略 ---")
    for spoken in IGNORE_CASES:
        payload, reason = solve_payload(spoken, cfg)
        good = payload is None
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} {spoken or '(空)':32s} -> 忽略（{reason}）")
    print("--- 贴回模式 ---")
    for mode, spoken, expect in [
        ("equation", "计算一加一", "1+1=2"),
        ("result", "计算一加一", "2"),
        ("raw", "计算一加一", "一加一"),
    ]:
        payload, reason = solve_payload(spoken, dict(cfg, mode=mode))
        good = payload == expect
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} {mode:9s} {spoken:10s} -> {payload or reason}")

    print("--- 热键解析 ---")
    for spec, expect in [("f2", {"f2"}), ("ctrl_r", {"ctrl_r"}),
                         ("ctrl+space", {"ctrl", "space"}), ("ctrl+shift+q", {"ctrl", "shift", "q"}),
                         (None, set())]:
        got = set(parse_hotkey(spec))
        good = got == expect
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} {str(spec):18s} -> {sorted(got)}")
    print("--- 按住/松手状态机 ---")
    events = []
    hk = PTTHotkeys(lambda: events.append("start"), lambda: events.append("stop"),
                    lambda: events.append("exit"), dict(cfg, hotkey="ctrl+space"))
    class K:
        def __init__(self, name=None, char=None):
            self.name, self.char = name, char
    for k in [K(name="ctrl"), K(name="space")]:
        hk.on_press(k)
    hk.on_release(K(name="space"))
    hk.on_release(K(name="ctrl"))
    good = events == ["start", "stop"]
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} ctrl+space 按住/松开 -> {events}")
    events.clear()
    hk.on_press(K(name="ctrl"))
    hk.on_press(K(name="alt"))
    hk.on_press(K(char="q"))
    good = "exit" in events and "start" not in events
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} 退出键不触发录音 -> {events}")

    print("--- 单/纯修饰键热键 ---")
    for spec, keys in [("ctrl", ["ctrl"]), ("shift", ["shift"]),
                       ("ctrl+shift", ["ctrl", "shift"]), ("ctrl+alt", ["ctrl", "alt"])]:
        events.clear()
        hk_mod = PTTHotkeys(lambda: events.append("start"), lambda: events.append("stop"),
                            lambda: events.append("exit"),
                            dict(cfg, hotkey=spec, result_hotkey="", exit_hotkey=""))
        for k in keys:
            hk_mod.on_press(K(name=k))
        for k in reversed(keys):
            hk_mod.on_release(K(name=k))
        good = events == ["start", "stop"]
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} {spec:12s} 按住/松开 -> {events}")

    print("--- 双热键输出模式 ---")
    events, modes = [], []
    hk2 = PTTHotkeys(lambda: (events.append("start"), modes.append(hk2.active_mode)),
                     lambda: events.append("stop"),
                     lambda: events.append("exit"),
                     dict(cfg, hotkey="f2", result_hotkey="ctrl+f3", exit_hotkey="ctrl+alt+q"))
    hk2.on_press(K(name="f2"))
    hk2.on_release(K(name="f2"))
    for k in [K(name="ctrl"), K(name="f3")]:
        hk2.on_press(k)
    hk2.on_release(K(name="f3"))
    hk2.on_release(K(name="ctrl"))
    good = events == ["start", "stop", "start", "stop"] and modes == [None, "result"]
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} f2=主模式 / ctrl+f3=只出结果 -> {events}, {modes}")

    print("--- 长短按区分（短按打字 / 长按语音）---")
    VK_SPACE, VK_MENU, VK_OEM_COMMA = 0x20, 0x12, 0xBC
    events, sent = [], []
    hh = hold_hotkeys.HoldHotkeys(lambda: events.append("start"),
                                  lambda: events.append("stop"),
                                  lambda: events.append("exit"),
                                  dict(cfg, hotkey="space", result_hotkey="", exit_hotkey="",
                                       hold_delay=0.15))
    hh._send_key = lambda vk, scan, flags, up: sent.append((vk, up))
    # 短按空格：拦下后原样补发，不触发录音
    c1 = hh.handle_key(VK_SPACE, 0, False)
    time.sleep(0.04)
    c2 = hh.handle_key(VK_SPACE, 0, True)
    good = c1 and c2 and not events and sent == [(VK_SPACE, False), (VK_SPACE, True)]
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} 短按空格 -> 补发按键、不录音，sent={sent}")
    sent.clear()
    # 长按空格：0.15s 后触发录音，期间重复按下与松开都不传给前台
    c3 = hh.handle_key(VK_SPACE, 0, False)
    time.sleep(0.22)
    c4 = hh.handle_key(VK_SPACE, 0, False)  # 自动重复
    c5 = hh.handle_key(VK_SPACE, 0, True)
    good = c3 and c4 and c5 and events == ["start", "stop"] and not sent
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} 长按空格 -> 触发录音、不敲空格，events={events}")
    # 右 Alt + , / . / / 三个专用组合：严格分左右、按住即触发、不打字
    VK_LMENU, VK_RMENU = 0xA4, 0xA5
    VK_COMMA, VK_PERIOD, VK_SLASH = 0xBC, 0xBE, 0xBF
    VK_CTRL = 0x11  # Windows 按右 Alt(AltGr) 时会伴随产生左 Ctrl
    events, sent = [], []
    hh_alt = hold_hotkeys.HoldHotkeys(lambda: events.append(("start", hh_alt.active_mode)),
                                      lambda: events.append("stop"),
                                      lambda: events.append("exit"),
                                      dict(cfg, hotkey="alt_r+,", result_hotkey="alt_r+.",
                                           exit_hotkey="alt_r+/", hold_delay=0.15))
    hh_alt._send_key = lambda vk, scan, flags, up: sent.append((vk, up))
    # 左 Alt + 逗号：不触发，也不拦截（留给正常打字）
    l1 = hh_alt.handle_key(VK_LMENU, 0, False)
    l2 = hh_alt.handle_key(VK_COMMA, 0, False)
    hh_alt.handle_key(VK_COMMA, 0, True)
    hh_alt.handle_key(VK_LMENU, 0, True)
    good = not l1 and not l2 and not events and not sent
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} 左 Alt+逗号 -> 不触发、放行打字")
    # 右 Alt + 逗号（含 AltGr 伴随 Ctrl）：立即触发，逗号不输入
    r1 = hh_alt.handle_key(VK_CTRL, 0, False)
    r2 = hh_alt.handle_key(VK_RMENU, 0, False)
    r3 = hh_alt.handle_key(VK_COMMA, 0, False)
    r4 = hh_alt.handle_key(VK_COMMA, 0, True)
    hh_alt.handle_key(VK_RMENU, 0, True)
    hh_alt.handle_key(VK_CTRL, 0, True)
    good = not r1 and not r2 and r3 and r4 and events == [("start", None), "stop"] and not sent
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} 右 Alt+逗号 -> 立即触发、不输入逗号，events={events}")
    # 右 Alt + 句号 -> 只出结果模式
    events.clear()
    hh_alt.handle_key(VK_RMENU, 0, False)
    hh_alt.handle_key(VK_PERIOD, 0, False)
    hh_alt.handle_key(VK_PERIOD, 0, True)
    hh_alt.handle_key(VK_RMENU, 0, True)
    good = events == [("start", "result"), "stop"]
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} 右 Alt+句号 -> 只出结果，events={events}")
    # 右 Alt + 斜杠 -> 退出
    events.clear()
    hh_alt.handle_key(VK_RMENU, 0, False)
    hh_alt.handle_key(VK_SLASH, 0, False)
    hh_alt.handle_key(VK_SLASH, 0, True)
    hh_alt.handle_key(VK_RMENU, 0, True)
    good = events == ["exit", "stop"]
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} 右 Alt+斜杠 -> 退出，events={events}")
    # 历史配置把 AltGr 虚拟 Ctrl 一并录进来（ctrl+alt_r+,）：仍匹配且不输入逗号
    events.clear(); sent.clear()
    hh_legacy = hold_hotkeys.HoldHotkeys(lambda: events.append("start"),
                                         lambda: events.append("stop"),
                                         lambda: events.append("exit"),
                                         dict(cfg, hotkey="ctrl+alt_r+,", result_hotkey="",
                                              exit_hotkey="", hold_delay=0.15))
    hh_legacy._send_key = lambda vk, scan, flags, up: sent.append((vk, up))
    hh_legacy.handle_key(0xA2, 0, False, True, 0x10)  # AltGr 注入左 Ctrl
    hh_legacy.handle_key(VK_RMENU, 0x38, False, False, 0)
    c1 = hh_legacy.handle_key(VK_COMMA, 0x33, False, False, 0)
    c2 = hh_legacy.handle_key(VK_COMMA, 0x33, False, False, 0)  # 自动重复
    c3 = hh_legacy.handle_key(VK_COMMA, 0x33, True, False, 0)
    hh_legacy.handle_key(VK_RMENU, 0x38, True, False, 0)
    hh_legacy.handle_key(0xA2, 0, True, False, 0x10)
    good = c1 and c2 and c3 and events == ["start", "stop"] and not sent
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} AltGr 虚拟 Ctrl 历史配置 -> 仍拦截逗号，events={events}")
    hh_legacy.stop()
    # 低层钩子把右 Alt 报成通用 VK_MENU + 扩展标志时，也能正确识别
    events.clear(); sent.clear()
    hh_vk = hold_hotkeys.HoldHotkeys(lambda: events.append("start"),
                                     lambda: events.append("stop"),
                                     lambda: events.append("exit"),
                                     dict(cfg, hotkey="alt_r+,", result_hotkey="",
                                          exit_hotkey="", hold_delay=0.15))
    hh_vk._send_key = lambda vk, scan, flags, up: sent.append((vk, up))
    hh_vk.handle_key(VK_MENU, 0x38, False, False, 0x01)
    c1 = hh_vk.handle_key(VK_COMMA, 0x33, False, False, 0)
    c2 = hh_vk.handle_key(VK_COMMA, 0x33, True, False, 0)
    hh_vk.handle_key(VK_MENU, 0x38, True, False, 0x01)
    good = c1 and c2 and events == ["start", "stop"] and not sent
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} VK_MENU+扩展标志 -> 识别为右 Alt，events={events}")
    hh_vk.stop()
    hh_alt.stop()
    hh.stop()

    print("--- 无剪贴板环境降级 ---")
    try:
        okpaste, msg = paste_silently("1+1=2", cfg)
        print(f"  OK  无剪贴板/无显示环境不崩溃 -> ({okpaste}, {msg})")
    except Exception as e:
        ok = False
        print(f"  FAIL 抛异常：{type(e).__name__}: {e}")

    print("--- 模型后端优先级 ---")
    from recognizer import candidates_for
    order = [getattr(c, "kind", c.name) for c in candidates_for(dict(cfg, backend="auto"))]
    good = order[:3] == ["sensevoice", "paraformer", "xasr"]
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} auto 顺序 -> {order}")
    for b in ("sensevoice", "paraformer", "xasr", "vosk", "whisper", "google"):
        cs = candidates_for(dict(cfg, backend=b))
        good = len(cs) == 1
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} backend={b:12s} -> {[getattr(c, 'kind', c.name) for c in cs]}")

    print("--- 纠错不越界 ---")
    for t in ["明天开会", "一加一", "帮我打开记事本", "计算等于多少"]:
        got = repair_calc_text(t, cfg)
        # 非触发句必须原样返回；触发句只做保守字映射
        good = got == t
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} {t:20s} -> {got}")
    off = dict(cfg, domain_correct=False)
    good = repair_calc_text("计算一家一", off) == "计算一家一"
    ok &= good
    print(f"  {'OK ' if good else 'FAIL'} 关闭纠错开关 -> 原文不动")

    print("--- 安全拒绝（不走 eval）---")
    for bad in ["打开记事本", "你好世界", "__import__('os')"]:
        try:
            to_expression(bad)
            good = False
        except ParseError:
            good = True
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} 解析拒绝: {bad}")
    for bad in ["1/0", "__import__('os')", "2**100"]:
        try:
            evaluate(bad)
            good = False
        except EvalError:
            good = True
        ok &= good
        print(f"  {'OK ' if good else 'FAIL'} 求值拒绝: {bad}")

    print("\n结果：", "全部通过" if ok else "存在失败")
    return 0 if ok else 1


def _open_settings(daemon: "Daemon"):
    from settings_ui import SettingsDialog
    dlg = SettingsDialog(dict(daemon.cfg))
    dlg.saved.connect(lambda new, keys: daemon.apply_settings(new, keys))
    dlg.exec()


def _run_tray(cfg: dict, rec: BaseRecognizer, note: str, foreground: bool) -> None:
    """托盘主路径：Qt 事件循环在主线程，录音/识别在工作线程。"""
    from PyQt6.QtWidgets import QApplication
    from tray import TrayController

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    daemon = Daemon(cfg, rec, foreground=foreground, note=note)
    daemon.start()

    tray = TrayController(app)
    daemon.tray = tray
    tray.open_settings.connect(lambda: _open_settings(daemon))

    def _restart():
        daemon._rebuild_recognizer()
        daemon._restart_hotkeys()
        tray.show_message("PTTCalc", "服务已重启")

    tray.restart_service.connect(_restart)
    tray.quit_app.connect(app.quit)
    tray.show()
    if note:
        tray.show_message("PTTCalc", note)

    app.exec()
    daemon.shutdown()


def main() -> int:
    ap = argparse.ArgumentParser(description="后台语音算式服务：按住说话，松手自动贴回")
    ap.add_argument("--config", help="配置文件路径（默认同目录 config.json）")
    ap.add_argument("--foreground", action="store_true", help="前台运行并打印日志（调试用，不显示托盘）")
    ap.add_argument("--selftest", action="store_true", help="只跑触发词/求值/热键自检，不启动服务")
    ap.add_argument("--text", help="不启动服务，模拟一句语音的处理结果")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.selftest:
        return selftest(cfg)
    if args.text:
        payload, reason = solve_payload(args.text, cfg)
        print(f"{args.text} -> {payload}" if payload else f"静默忽略：{reason}")
        return 0 if payload else 1

    rec, note = build_recognizer(cfg)
    if args.foreground:
        # 显式前台模式：不启动托盘
        Daemon(cfg, rec, foreground=True, note=note).run_foreground()
        return 0

    try:
        _run_tray(cfg, rec, note, foreground=False)
    except Exception as e:  # 无显示环境 / Qt 初始化失败时降级前台循环
        logging.warning("托盘界面不可用，降级前台模式：%s: %s", type(e).__name__, e)
        Daemon(cfg, rec, foreground=True, note=note).run_foreground()
    return 0


if __name__ == "__main__":
    sys.exit(main())
