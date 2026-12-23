# -*- coding: utf-8 -*-
"""可插拔的语音识别后端。

精度优先：sherpa-onnx 的 SenseVoice / Paraformer / X-ASR 整句模型，
本机离线、无 torch、CPU 即可跑；其次才是 Vosk 大模型 / Whisper。
缺依赖或缺模型时自动降级，保证程序不会静默地"以为在跑"。
"""
from __future__ import annotations

import glob
import json
import os
import queue
import threading
from typing import Callable, Optional

from config_store import app_dir

__all__ = ["BaseRecognizer", "TextRecognizer", "SherpaOnnxRecognizer",
           "VoskRecognizer", "WhisperRecognizer", "GoogleRecognizer", "build_recognizer"]

# 模型根目录基准：打包后为 exe 所在目录（外置 models），开发态为脚本目录
HERE = app_dir()


def _abs_model(path: Optional[str]) -> str:
    """相对路径兜底基于程序目录解析，避免打包后工作目录不确定导致找不到模型。"""
    if not path:
        return path
    if os.path.isabs(path):
        return path
    if os.path.isdir(path):
        return os.path.abspath(path)
    return os.path.join(HERE, "models", path)


class BaseRecognizer:
    name = "base"
    hint = ""

    def start(self, on_partial: Callable[[str], None]) -> None:
        raise NotImplementedError

    def stop(self) -> str:
        raise NotImplementedError

    def close(self) -> None:
        """释放麦克风/模型等资源；重建后端或退出服务前调用。默认无操作。"""

    def feed_text(self, text: str) -> None:
        pass


class TextRecognizer(BaseRecognizer):
    """无麦克风 / 自检后端：直接把输入框文字当作识别结果。"""
    name = "text"
    hint = "文本输入模式：直接打字，回车出结果"

    def __init__(self):
        self._text = ""
        self._partial = None

    def start(self, on_partial):
        self._text = ""
        self._partial = on_partial

    def feed_text(self, text):
        self._text = text
        if self._partial:
            self._partial(text)

    def stop(self):
        return self._text.strip()


class _MicRecorder:
    """用 sounddevice 录 16kHz 单声道 int16，供各后端复用。"""

    def __init__(self, samplerate: int = 16000):
        self.sr = samplerate
        self.q: queue.Queue = queue.Queue()
        self.stream = None
        self._stop = threading.Event()

    def start(self):
        import sounddevice as sd
        self.q = queue.Queue()
        self._stop.clear()

        def callback(indata, frames, time_info, status):
            if not self._stop.is_set():
                self.q.put(bytes(indata))

        self.stream = sd.RawInputStream(
            samplerate=self.sr, blocksize=8000, dtype="int16",
            channels=1, callback=callback,
        )
        self.stream.start()

    def chunks(self):
        while not (self._stop.is_set() and self.q.empty()):
            try:
                yield self.q.get(timeout=0.05)
            except queue.Empty:
                continue

    def stop(self):
        self._stop.set()
        # 排空残留音频队列，避免 chunks() 在 stop 后还卡在取残留数据上
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None


def _find_sherpa_files(model_dir: str, kind: str) -> Optional[tuple[str, str, str]]:
    """返回 (model, tokens, 说明)；兼容官方 release 目录结构。"""
    if kind == "xasr":
        enc = os.path.join(model_dir, "*encoder*.onnx")
        dec = os.path.join(model_dir, "*decoder*.onnx")
        join = os.path.join(model_dir, "*joiner*.onnx")
        tok = os.path.join(model_dir, "tokens.txt")
        e, d, j = glob.glob(enc), glob.glob(dec), glob.glob(join)
        if e and d and j and os.path.isfile(tok):
            return e[0], tok, ""
        return None
    # sensevoice / paraformer：model.int8.onnx 优先，其次 model.onnx
    for pattern in ("model.int8.onnx", "model.onnx", "*.int8.onnx", "*.onnx"):
        hits = glob.glob(os.path.join(model_dir, "**", pattern), recursive=True)
        if hits:
            tok = os.path.join(model_dir, "tokens.txt")
            if os.path.isfile(tok):
                return hits[0], tok, ""
    return None


class SherpaOnnxRecognizer(BaseRecognizer):
    """sherpa-onnx 整句识别（精度优先，本机离线，CPU 即可）。

    kind:
      sensevoice  SenseVoice-Small int8，约 229MB，CER 约 8%，约 67x 实时  ← 默认推荐
      paraformer  Paraformer-Large，官方中文最高精度档，模型更大
      xasr        X-ASR Zipformer transducer int8 2026-06-03，中英双语带标点
    """
    name = "sherpa"
    DEFAULT_DIR = {
        "sensevoice": os.path.join(HERE, "models", "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"),
        "paraformer": os.path.join(HERE, "models", "sherpa-onnx-paraformer-zh-small-2024-03-09"),
        "xasr": os.path.join(HERE, "models", "sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03"),
    }

    def __init__(self, kind: str = "sensevoice", model_dir: Optional[str] = None,
                 num_threads: int = 2, use_itn: bool = False, hotwords_file: str = "",
                 hotwords_score: float = 2.0):
        self.kind = kind
        self.model_dir = model_dir or self.DEFAULT_DIR.get(kind, "")
        self.num_threads = int(num_threads)
        self.use_itn = bool(use_itn)          # 默认关闭：保持中文数字原样交给算式解析器
        self.hotwords_file = hotwords_file
        self.hotwords_score = float(hotwords_score)
        self.files = _find_sherpa_files(self.model_dir, kind) if kind == "xasr" else None
        self.hint = f"sherpa-onnx {kind}（本机离线），模型：{self.model_dir}"
        self.mic = _MicRecorder()
        self.worker = None
        self.final = {"text": ""}
        self._recognizer = None  # 底层识别器缓存：只加载一次，避免每次按键重载模型

    @property
    def available(self):
        import importlib.util as u
        if u.find_spec("sherpa_onnx") is None or u.find_spec("sounddevice") is None:
            return False
        return _find_sherpa_files(self.model_dir, self.kind) is not None

    def _build(self):
        if self._recognizer is not None:
            return self._recognizer
        import sherpa_onnx
        model, tokens, _ = _find_sherpa_files(self.model_dir, self.kind)
        common = dict(tokens=tokens, num_threads=self.num_threads, debug=False)
        if self.kind == "xasr":
            e = glob.glob(os.path.join(self.model_dir, "*encoder*.onnx"))[0]
            d = glob.glob(os.path.join(self.model_dir, "*decoder*.onnx"))[0]
            j = glob.glob(os.path.join(self.model_dir, "*joiner*.onnx"))[0]
            kw = dict(encoder=e, decoder=d, joiner=j,
                      decoding_method="modified_beam_search")
            if self.hotwords_file and os.path.isfile(self.hotwords_file):
                kw.update(hotwords_file=self.hotwords_file,
                          hotwords_score=self.hotwords_score)
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(**common, **kw)
        elif self.kind == "paraformer":
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_paraformer(
                paraformer=model, use_itn=self.use_itn, **common)
        else:
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=model, use_itn=self.use_itn, **common)
        return self._recognizer

    def start(self, on_partial):
        self.final = {"text": ""}
        self.mic.start()
        on_partial("正在聆听…")

        def run():
            import numpy as np
            chunks = [c for c in self.mic.chunks()]
            audio = np.frombuffer(b"".join(chunks), dtype=np.int16).astype("float32") / 32768.0
            if audio.size == 0:
                return
            try:
                recognizer = self._build()
                stream = recognizer.create_stream()
                stream.accept_waveform(self.mic.sr, audio)
                recognizer.decode_stream(stream)
                self.final["text"] = (stream.result.text or "").strip()
            except Exception as e:
                self.final["error"] = f"{type(e).__name__}: {e}"

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def stop(self):
        self.mic.stop()
        if self.worker:
            self.worker.join(timeout=30.0)
        return self.final["text"].strip()

    def close(self):
        self.mic.stop()
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=2.0)
        self._recognizer = None

class VoskRecognizer(BaseRecognizer):
    """Vosk 流式识别。小模型 42MB 精度一般，大模型 1.3GB 精度约翻倍。"""
    name = "vosk"

    def __init__(self, model_path: str, grammar: Optional[str] = None):
        self.model_path = _abs_model(model_path)
        self.grammar = grammar
        self.hint = f"Vosk 流式识别，模型：{self.model_path}"
        self.mic = _MicRecorder()
        self.worker: Optional[threading.Thread] = None
        self.final = {"text": ""}
        self._model = None  # Model 缓存：只加载一次

    @property
    def available(self):
        import importlib.util as u
        return (u.find_spec("vosk") is not None and u.find_spec("sounddevice") is not None
                and os.path.isdir(self.model_path))

    def start(self, on_partial):
        from vosk import Model, KaldiRecognizer
        if self._model is None:
            self._model = Model(self.model_path)
        rec = KaldiRecognizer(self._model, self.mic.sr)
        rec.SetWords(True)
        if self.grammar:
            try:
                rec.SetGrammar(self.grammar)   # 小模型可限制在算式词表内，显著提准确率
            except Exception:
                pass
        self.final = {"text": ""}
        self.mic.start()

        def run():
            for chunk in self.mic.chunks():
                if rec.AcceptWaveform(chunk):
                    text = (json.loads(rec.FinalResult()).get("text") or "").replace(" ", "")
                    if text:
                        cur = self.final["text"]
                        self.final["text"] = (cur + text) if cur else text
                        on_partial(self.final["text"])
                else:
                    p = (json.loads(rec.PartialResult()).get("partial") or "").replace(" ", "")
                    if p:
                        on_partial((self.final["text"] + p) if self.final["text"] else p)
            tail = (json.loads(rec.FinalResult()).get("text") or "").replace(" ", "")
            if tail:
                self.final["text"] += tail

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def stop(self):
        self.mic.stop()
        if self.worker:
            self.worker.join(timeout=2.0)
        return self.final["text"].strip()

    def close(self):
        self.mic.stop()
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=2.0)
        self._model = None


class WhisperRecognizer(BaseRecognizer):
    """faster-whisper 本地模型，整句转写。中文用 large-v3-turbo + 提示词更稳。"""
    name = "whisper"

    def __init__(self, model_size: str = "large-v3-turbo", device: str = "cpu",
                 compute_type: str = "int8", initial_prompt: str = "以下是普通话说的算术算式，包含数字和加减乘除。"):
        self.model_size, self.device = model_size, device
        self.compute_type, self.initial_prompt = compute_type, initial_prompt
        self.hint = f"faster-whisper 本地识别（{model_size}/{compute_type}）"
        self.mic = _MicRecorder()
        self.worker = None
        self.final = {"text": ""}
        self._model = None  # WhisperModel 缓存：只加载一次

    @property
    def available(self):
        import importlib.util as u
        return u.find_spec("faster_whisper") is not None and u.find_spec("sounddevice") is not None

    def start(self, on_partial):
        self.final = {"text": ""}
        self.mic.start()
        on_partial("正在聆听…")

        def run():
            import numpy as np
            chunks = [c for c in self.mic.chunks()]
            audio = np.frombuffer(b"".join(chunks), dtype=np.int16).astype("float32") / 32768.0
            if audio.size == 0:
                return
            try:
                if self._model is None:
                    from faster_whisper import WhisperModel
                    self._model = WhisperModel(self.model_size, device=self.device,
                                                compute_type=self.compute_type)
                segments, _ = self._model.transcribe(
                    audio, language="zh", beam_size=5,
                    initial_prompt=self.initial_prompt,
                    condition_on_previous_text=False, vad_filter=True)
                self.final["text"] = "".join(s.text for s in segments).strip()
            except Exception as e:
                self.final["error"] = f"{type(e).__name__}: {e}"

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def stop(self):
        self.mic.stop()
        if self.worker:
            self.worker.join(timeout=60.0)
        return self.final["text"].strip()

    def close(self):
        self.mic.stop()
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=2.0)
        self._model = None


class GoogleRecognizer(BaseRecognizer):
    """联网兜底（SpeechRecognition 的 Google 中文接口）。"""
    name = "google"
    hint = "联网识别（Google 语音接口），需可访问外网"

    def __init__(self, language: str = "zh-CN"):
        self.language = language
        self.audio = {}
        self.worker = None

    @property
    def available(self):
        import importlib.util as u
        return u.find_spec("speech_recognition") is not None

    def start(self, on_partial):
        import speech_recognition as sr
        self.audio = {}
        on_partial("正在聆听…")
        r = sr.Recognizer()

        def run():
            try:
                with sr.Microphone() as source:
                    r.adjust_for_ambient_noise(source, duration=0.3)
                    self.audio["data"] = r.listen(source, timeout=8, phrase_time_limit=15)
            except Exception as e:
                self.audio["error"] = str(e)

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def stop(self):
        if self.worker:
            self.worker.join(timeout=20.0)
        if "data" not in self.audio:
            return ""
        import speech_recognition as sr
        try:
            return sr.Recognizer().recognize_google(self.audio["data"], language=self.language)
        except Exception:
            return ""

    def close(self):
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=2.0)
        self.audio = {}


# 后端名 -> 构造顺序（精度优先，google 联网兜底排在末尾）
_ORDER = ["sensevoice", "paraformer", "xasr", "vosk", "whisper", "google"]


def candidates_for(cfg: dict) -> list[BaseRecognizer]:
    backend = cfg.get("backend", "auto")
    kinds = _ORDER if backend == "auto" else [backend]
    out = []
    for kind in kinds:
        if kind in ("sensevoice", "paraformer", "xasr"):
            out.append(SherpaOnnxRecognizer(
                kind=kind,
                model_dir=cfg.get("sherpa_model_dir") or None,
                num_threads=cfg.get("num_threads", 2),
                use_itn=cfg.get("use_itn", False),
                hotwords_file=cfg.get("hotwords_file", ""),
                hotwords_score=cfg.get("hotwords_score", 2.0),
            ))
        elif kind == "vosk":
            out.append(VoskRecognizer(cfg.get("vosk_model", "models/vosk-model-cn-0.22"),
                                      grammar=cfg.get("vosk_grammar")))
        elif kind == "whisper":
            out.append(WhisperRecognizer(
                cfg.get("whisper_model", "large-v3-turbo"),
                compute_type=cfg.get("whisper_compute_type", "int8"),
                initial_prompt=cfg.get("whisper_prompt", "以下是普通话说的算术算式，包含数字和加减乘除。")))
        elif kind == "google":
            out.append(GoogleRecognizer(cfg.get("language", "zh-CN")))
    return out


def build_recognizer(config: dict) -> tuple[BaseRecognizer, str]:
    tried = []
    for c in candidates_for(config):
        try:
            if c.available:
                return c, ""
            tried.append(f"{c.kind if hasattr(c, 'kind') else c.name}: 缺依赖或模型未下载")
        except Exception as e:
            tried.append(f"{c.name}: {type(e).__name__}")
    note = ("没有可用的语音识别后端，已降级为文本输入模式。\n"
            "推荐：pip install sherpa-onnx sounddevice，再按 README.md 下载 SenseVoice int8 模型。\n"
            "已尝试：" + "；".join(tried))
    return TextRecognizer(), note
