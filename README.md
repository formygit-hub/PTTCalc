# PTTCalc · 语音算式后台服务（高精度模型版）

纯后台语音计算工具：按住快捷键说「计算一加一」，松手后本机识别 → 领域纠错 → 解析 → 求值 → 自动把结果粘贴回当前输入框。平时**无主窗口**，仅在右下角保留一个**托盘图标**；右键托盘可打开设置、重启服务或退出。非「计算」开头的话一律静默忽略。

```
按住快捷键  ──▶  说「计算一加一」
松手        ──▶  本机识别 → 领域纠错 → 解析 → 求值 → 自动粘贴
当前 App    ──▶  1+1=2（或只出结果 2，可在设置里切换）
```

---

## 1. 选型依据（为什么用 SenseVoice）

| 模型 | 体积 | 中文准确率 | 速度 / 内存 | 适配度 |
|---|---|---|---|---|
| Vosk small（旧默认） | 42 MB | CER 23.54 / 17.15 | 流式、极轻 | ❌ 短数字同音错多 |
| Vosk big `vosk-model-cn-0.22` | 1.3 GB | CER 13.98 / 7.43 | CPU 内存按 16GB 准备 | ⭕ 近乎腰斩，仍是流式模型 |
| **SenseVoice-Small int8（新默认）** | **约 229 MB** | **CER 约 8.0%** | **约 67× 实时** | ✅ **精度、速度、体积最均衡** |
| Paraformer-Large | 约 1 GB | 官方中文最高精度档 | CPU 可用，启动慢 | ✅ 精度优先可选 |
| X-ASR Zipformer int8 | 约 200 MB | 中英双语带标点 | 快，支持热词提权 | ✅ 可加算式热词 |
| Whisper large-v3-turbo | 约 1.5 GB | CER 约 8.2% | 慢且吃内存 | ❌ 不适合松手即出 |

Vosk 是流式模型，边说边定字，同音字容易错；SenseVoice / Paraformer 是整句非自回归模型，读完整句再出字，正好匹配「按住说完松手」的节奏。SenseVoice 自带 ITN 数字归一化，这里默认关掉（`use_itn: false`），保留中文数字交给自研算式解析器。

**领域纠错**：严格限定「计算」开头后，正文里的「家/衣/山/成」几乎必然是同音错，求值前纠回「加/一/三/乘」。只在封闭领域生效，普通语句一字不动，可用 `domain_correct: false` 关闭。

## 2. 安装（开发态，只做一次）

```bash
cd vlow_lite
pip install -r requirements.txt     # PyQt6 / sherpa-onnx / sounddevice / numpy / pynput / pyperclip
```

> 本交付包已**内置 SenseVoice int8 模型**（`models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09/`），开箱即用，无需再下载。

如模型缺失需手动补回（压缩包约 158 MB，解压后 `model.int8.onnx` 约 227 MB），也可以启动后在「设置 → 模型」里一键下载：

```bash
mkdir -p models && cd models
# 官方地址（国内较慢可改用下方代理前缀）
curl -LO https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2
# 国内代理：在原 URL 前加  https://gh-proxy.at9.net/
tar xf sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2
cd ..
```

不装模型也能先验证计算链路：

```bash
python3 daemon.py --selftest        # 纠错/求值/热键/模式/后端优先级/安全拒绝自检
python3 daemon.py --text "计算一加一"
python3 daemon.py --foreground      # 前台调试，不显示托盘，日志打到屏幕
```

## 3. 启动与托盘

| 方式 | 说明 |
|---|---|
| 常规启动 | `python3 daemon.py`（或 Windows 双击 `启动_无窗口.bat`），后台驻留并显示托盘图标 |
| 前台调试 | `python3 daemon.py --foreground`，无托盘，日志打印到屏幕 |
| 托盘菜单 | 右键托盘图标：**设置…** / **重启服务** / **退出**；双击托盘也可打开设置 |

开机自启动在「设置 → 开机自启动」里勾选（写入当前用户注册表，无需管理员）。

## 4. 设置菜单

右键托盘 →「设置…」，分四个分组：

### 常规
- **贴回内容（主热键）**：`列公式（1+1=2）` / `只出结果（2）` / `贴识别原文`，决定按住「语音输入键」时的输出；按住「只出结果键」始终只贴结果 `2`，无需切换。
- **触发词**：默认「计算」；可改。
- **仅识别以触发词开头的句子**：严格触发开关。
- **封闭领域同音纠错**：家→加、衣→一…。
- **朗读计算结果**：可选，需 `pyttsx3`。
- **粘贴后还原原剪贴板**；**三角函数角度制**；**结果最大小数位**。

### 热键
- **语音输入键（列公式/主模式）**：按住说话、松开结束；支持单个功能键（如 F2）、单个/左右修饰键（如 右 Alt）、纯修饰键组合（如 左 Ctrl+Shift）以及带普通键的组合（如 右 Alt+,）。输出按「常规 → 贴回内容（主热键）」，默认 `1+1=2`。
- **只出结果键（按住说话）**：独立热键，按住时始终只贴结果 `2`；留空即不启用。与主热键、退出键不能相同或互相包含。
- **退出服务键**：可录制单键或组合键；留空即禁用。
- 点击输入框后直接按键盘录制（Esc / Backspace 清空），兼容中文输入法，**左右 Ctrl/Shift/Alt/Win 严格区分**（如 `右 Alt+,` 显示为「右 Alt + ,」）。录制修饰键时直接松开即只录修饰键；继续按其他键则录成组合键。旧配置中的裸 `alt` 等仍兼容左右两侧。
- **带普通键的组合（如 右 Alt+, / . / /）**：按住即触发并拦下整个组合，不会在微信等输入框里输入逗号、句号或斜杠。
- **短按打字 / 长按语音（Windows 默认开启）**：针对空格、单修饰键等单键热键——短按（0.2 秒内松开）原样补发给前台，照常打字；长按不放才触发语音，期间拦下该键，不会敲出空格。取消勾选「热键 → 短按打字 / 长按语音」可回退旧的立即触发模式。

### 模型
- **识别后端**：自动挑选 / SenseVoice / Paraformer / X-ASR / Vosk / Whisper / Google。
- **模型目录**：浏览选择本地模型目录；离线后端会显示就绪状态（✔/✘）。
- **下载所选模型**：后台线程下载并解压到 `models` 目录，带进度条；也可手动下载后用「浏览…」定位。Whisper 首次运行自动下载，Google 为联网接口，均无需本地模型。

### 开机自启动
- 勾选后写入当前用户注册表 `…\CurrentVersion\Run`，开机后台运行；取消勾选即移除。仅 Windows 支持。

> 保存后：贴回模式、触发词、纠错、朗读、剪贴板、角度制、小数位等**即时生效**；热键、后端、模型目录等**需重建**，保存时会自动重建，也可用托盘「重启服务」手动生效。

## 5. 配置项（config.json）

首次启动在程序（或 exe）旁生成 `config.json`，可手动改，也可在设置界面改。

| 字段 | 默认 | 说明 |
|---|---|---|
| `mode` | `equation` | 主热键贴回模式：`equation` / `result` / `raw` |
| `hotkey` | `f2` | 语音输入热键（按 `mode` 贴回） |
| `result_hotkey` | `""` | 只出结果热键，按住时强制 `result` 模式；空值禁用 |
| `exit_hotkey` | `ctrl+alt+q` | 退出服务热键，空值禁用 |
| `hold_mode` | `true` | Windows 长短按区分（短按打字 / 长按语音）；`false` 回退立即触发 |
| `hold_delay` | `0.20` | 长按判定阈值（秒），范围 0.10–1.0 |
| `backend` | `sensevoice` | `sensevoice`（默认）/ `auto` / `paraformer` / `xasr` / `vosk` / `whisper` / `google` |
| `sherpa_model_dir` | `null` | 自定义 sherpa 模型目录 |
| `num_threads` | `2` | sherpa-onnx CPU 推理线程 |
| `use_itn` | `false` | SenseVoice 逆文本归一化 |
| `hotwords_file` / `hotwords_score` | `""` / `2.0` | 仅 xasr 后端热词提权 |
| `vosk_model` | `models/vosk-model-cn-0.22` | Vosk 模型目录 |
| `whisper_model` / `whisper_compute_type` / `whisper_prompt` | `large-v3-turbo` / `int8` / 算式提示 | Whisper 选项 |
| `language` | `zh-CN` | 识别语言 |
| `model_dir` | `models` | 模型下载根目录 |
| `domain_correct` | `true` | 封闭领域同音纠错 |
| `trigger` / `strict_trigger` | `计算` / `true` | 触发词与严格模式 |
| `trigger_aliases` | `[]` | 非严格模式补充别名 |
| `speak_result` | `false` | 朗读结果 |
| `restore_clipboard` / `restore_delay` | `true` / `0.3` | 粘贴后还原剪贴板 |
| `degrees` / `digits` | `true` / `10` | 角度制；最大小数位 |
| `autorun` | `false` | 开机自启动意图（实际状态以注册表为准） |
| `log_file` | `ptt_calc.log` | 日志路径 |

默认后端为 **SenseVoice-Small int8**。若设为 `auto`，则按 `sensevoice → paraformer → xasr → vosk → whisper → google` 顺序挑已装齐依赖和模型的后端，日志写明实际后端。

## 6. 说话与输出对照（自检已覆盖）

| 你说 | 松手后自动贴回（列公式模式） |
|---|---|
| 计算一加一 / 计算 1+1 / 计算，一加一 / 计算一下一加一 | `1+1=2` |
| 计算一家一 / 记算衣加衣（ASR 同音错） | `1+1=2` |
| 计算二十五家二十五 / 计算三成八 / 计算时减流 | `25+25=50` / `3*8=24` / `10-6=4` |
| 计算680加三乘以80等于多少 | `680+3*80=920` |
| 计算括号680加三回括号乘以80 | `(680+3)*80=54640` |
| 计算2500打八折再加上636 | `2500*0.8+636=2636` |
| 计算百分之八十的200 / 计算200的百分之十五 | `(80/100)*200=160` / `200*(15/100)=30` |
| 计算根号81加2的3次方 | `sqrt(81)+2^3=17` |
| 计算二分之一 / 计算三分之四 | `(1/2)=0.5` / `(4/3)=1.3333333333` |
| 计算九开方 / 计算八十一开根号 | `sqrt(9)=3` / `sqrt(81)=9` |
| 明天开会 / 一加一 / 帮我打开记事本 | **什么都不发生** |

支持：中文数字（含「两/俩」「点」「十百千万亿」与「三千五」简写）、四则、括号、乘方、百分比、折扣、分数、开方（前置「根号 X」与后置「X 开方/开根号」）、三角/对数函数、单位与疑问尾缀剥离。求值为递归下降解析器，**不用 eval**，白名单函数，注入尝试一律拒绝。

## 7. 打包成 Windows exe

> PyInstaller 不能交叉编译，需在 **Windows** 上打包；以下命令在 Windows 项目目录执行。

1. 装好 Python 3.10+，在项目目录打开命令行：

```bat
pip install -r requirements.txt
pip install pyinstaller
```

2. 双击 `build_exe.bat`，或手动执行：

```bat
pyinstaller --noconfirm --clean PTTCalc.spec
```

3. 产物在 `dist\PTTCalc\PTTCalc.exe`（目录版，启动更快、兼容性更好）。把整个 `dist\PTTCalc` 文件夹拷走即可；模型放在 exe 旁的 `models\` 目录，或首次运行后在设置里下载。

打包要点：
- `console=False`，无黑框窗口；托盘 + 设置界面由 PyQt6 提供。
- **模型不打进 exe**，外置在 `models\`，便于替换和减小体积。
- 配置、日志、模型目录都解析到 exe 所在目录（`sys.executable` 旁），不是临时解压目录。
- 如需自定义图标：准备 `assets\app.ico`，改 `PTTCalc.spec` 里的 `icon=`。
- 可选后端（vosk / faster-whisper / SpeechRecognition / pyttsx3）未安装不影响主程序，运行时自动降级。

## 8. 已知边界（如实说）

- 领域纠错是保守表，只纠「几乎不可能出现在算式正文里」的同音字，不猜语义；日志有原文可查，不放心可关闭。
- SenseVoice 是整句模型，说完松手才转写（短句基本瞬时），没有「边说边出字」；后台版本来不显示字幕。
- 模型在首次识别时加载（约 1 秒开销），之后驻留内存复用，不会每次按键重复加载；切换后端或退出服务时释放。
- 剪贴板方案对极少数禁用粘贴的输入框（部分游戏/银行控件）无效。
- macOS 权限：需在「系统设置 → 隐私与安全性 → 辅助功能 / 麦克风 / 输入监控」授权；开机自启动仅 Windows。
- 无显示环境（服务器/CI）起不了托盘，可用 `--selftest` / `--text` / `--foreground` 验证。
- 真机语音采集与识别需装好模型后跑一次；计算/纠错/粘贴编排链路已由自检覆盖。

## 9. 文件说明

| 文件 | 作用 |
|---|---|
| `daemon.py` | 后台服务主程序：热键状态机、触发判定、纠错、求值、粘贴、设置应用与重启、自检 |
| `hold_hotkeys.py` | Windows 低层键盘钩子：全热键短按打字 / 长按语音、拦截与补发 |
| `settings_ui.py` | PyQt6 设置对话框（常规 / 热键 / 模型 / 自启动） |
| `tray.py` | 系统托盘图标与右键菜单 |
| `recognizer.py` | 识别后端：sherpa-onnx 系 / Vosk / Whisper / Google / 文本兜底 |
| `config_store.py` | 配置默认值、枚举、读写（兼容打包后路径） |
| `model_manager.py` | 模型元数据、就绪检测、下载与解压 |
| `autostart.py` | Windows 注册表开机自启动增删查 |
| `parser_zh.py` | 中文口语 → 表达式（纯标准库） |
| `evaluator.py` | 安全求值器（纯标准库，无 eval） |
| `output.py` | 剪贴板 + 模拟粘贴 + 可选朗读 |
| `config.example.json` | 配置样例，复制为 `config.json` |
| `requirements.txt` | 依赖清单 |
| `PTTCalc.spec` / `build_exe.bat` | Windows 打包配置与一键打包脚本 |
| `启动_无窗口.bat` / `start_hidden.sh` | 开发态无窗口启动脚本 |
