# -*- coding: utf-8 -*-
"""中文口语算式 -> 可求值表达式。

纯标准库实现，不依赖任何第三方包，可单独导入测试。
"""
from __future__ import annotations

import re

__all__ = ["to_expression", "normalize_spoken", "cn_to_number", "ParseError"]


class ParseError(ValueError):
    pass


# ---------------------------------------------------------------- 数字
_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "俩": 2,
    "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
    "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5, "陆": 6, "柒": 7, "捌": 8, "玖": 9,
}
_UNITS = {"十": 10, "百": 100, "千": 1000, "拾": 10, "佰": 100, "仟": 1000}
_BIG_UNITS = {"万": 10_000, "亿": 100_000_000}
_DIGIT_CHARS = "".join(_DIGITS) + "".join(_UNITS) + "".join(_BIG_UNITS) + "点"
_NUM_RE = re.compile(r"[0-9" + _DIGIT_CHARS + r"][0-9\." + _DIGIT_CHARS + r"]*")


def _half_width(text: str) -> str:
    out = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000:
            out.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def _cn_int(s: str) -> int:
    total, section, num = 0, 0, 0
    max_small_unit = 0
    for ch in s:
        if ch in _DIGITS:
            num = _DIGITS[ch]
        elif ch in _UNITS:
            u = _UNITS[ch]
            max_small_unit = max(max_small_unit, u)
            section += (num if num else 1) * u
            num = 0
        elif ch in _BIG_UNITS:
            u = _BIG_UNITS[ch]
            total += (section + num) * u
            section, num = 0, 0
        else:
            raise ParseError(f"无法识别的数字字符: {ch}")
    # 口语简写：三千五 = 3500 / 三百五 = 350 / 一万二 = 12000
    if num and section and max_small_unit:
        unit_count = sum(1 for ch in s if ch in _UNITS)
        if unit_count == 1:
            return total + section + num * (max_small_unit // 10)
    if num and total and not section:
        return total + num * (total // 10)
    return total + section + num


def cn_to_number(s: str) -> str:
    """把一段中文/阿拉伯混合数字串转成阿拉伯数字字符串。"""
    s = s.strip()
    if not s:
        raise ParseError("空数字串")
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", s):
        return s
    if "点" in s:
        left, right = s.split("点", 1)
        left_val = _cn_int(left) if left else 0
        digits = "".join(str(_DIGITS[ch]) if ch in _DIGITS else ch for ch in right)
        if not re.fullmatch(r"[0-9]+", digits):
            raise ParseError(f"无法识别的小数部分: {right}")
        return f"{left_val}.{digits}"
    return str(_cn_int(s))


# ---------------------------------------------------------------- 词表
# 长词优先，避免「加上」被「加」先切开
_OPS = [
    ("乘以", "*"), ("乘上", "*"), ("除以", "/"), ("加上", "+"), ("减去", "-"),
    ("再加", "+"), ("再减", "-"), ("再乘", "*"), ("再除", "/"),
    ("加个", "+"), ("减掉", "-"), ("乘个", "*"),
    ("左括号", "("), ("右括号", ")"), ("回括号", ")"), ("括号完了", ")"),
    ("开括号", "("), ("闭括号", ")"),
    ("的次方", "^"), ("的次幂", "^"), ("的平方", "^2"), ("的立方", "^3"),
    ("次方", ""), ("次幂", ""), ("平方", "^2"), ("立方", "^3"),
    ("乘以负", "*-"), ("加上负", "+-"),
    ("负", "-"),
    ("乘", "*"), ("加", "+"), ("减", "-"), ("除", "/"),
    ("×", "*"), ("÷", "/"), ("（", "("), ("）", ")"),
    ("括号", "("), ("的", "^"),
    ("幂", ""), ("等于", ""), ("=", ""),
]

_NOISE = [
    "计算", "计算一下",
    "等于多少", "得多少", "是多少", "多少", "等于几", "算一下", "算一下", "算算",
    "帮我", "请帮我", "请问", "算下", "结果", "答案", "一共", "总共", "合计",
    "嗯", "那个", "啊", "吧", "呢", "的话", "来", "再", "然后", "最后",
    "元", "块钱", "块", "斤", "公斤", "个", "米", "公里", "岁", "度", "人民币", "钱",
]

_FUNC_WORDS = ["平方根", "开根号", "开平方", "根号", "开方", "根号下"]


def _replace_longest(text: str, pairs: list[tuple[str, str]]) -> str:
    for word, repl in pairs:
        text = text.replace(word, repl)
    return text


def _discount_value(raw: str) -> str:
    """「八」->0.8, 「九五」->0.95, 「85」->0.85, 「十」->1.0"""
    if re.fullmatch(r"[0-9]+", raw):
        d = raw
    else:
        d = "".join(str(_DIGITS[ch]) for ch in raw if ch in _DIGITS)
    if not d:
        raise ParseError(f"无法识别的折扣: {raw}")
    if len(d) == 1:
        return f"0.{d}"
    return f"0.{d[0]}{d[1:]}"


def normalize_spoken(text: str) -> str:
    """口语清洗：只保留算式语义，返回归一化后的字符串（仍是中文数字）。"""
    s = _half_width(text).strip().lower()
    s = re.sub(r"\s+", "", s)

    # 价格口语：「三块五」-> 3.5（先于单位词剥离）
    s = re.sub(
        r"([0-9" + _DIGIT_CHARS + r"]+)块([0-9" + _DIGIT_CHARS + r"])",
        lambda m: m.group(1) + "点" + m.group(2), s,
    )

    # 「打九五折的200」-> 200*0.95（先处理带后缀数字的语序）
    s = re.sub(
        r"打([0-9" + _DIGIT_CHARS + r"]+)折的([0-9" + _DIGIT_CHARS + r"]+)",
        lambda m: cn_to_number(m.group(2)) + "*" + _discount_value(m.group(1)), s,
    )
    # 折扣：「打八折」-> *0.8
    s = re.sub(
        r"打([0-9" + _DIGIT_CHARS + r"]+)折",
        lambda m: "*" + _discount_value(m.group(1)), s,
    )

    # X 的百分之 Y -> X*(Y/100)；「200的百分之十五」-> 200*(15/100)（先于通用百分比规则）
    s = re.sub(
        r"([0-9" + _DIGIT_CHARS + r"]+)的百分之([0-9" + _DIGIT_CHARS + r"]+)",
        lambda m: cn_to_number(m.group(1)) + "*(" + cn_to_number(m.group(2)) + "/100)",
        s,
    )

    # 百分之 X -> (X/100)；「百分之八十的200」-> (80/100)*200
    s = re.sub(
        r"百分之([0-9" + _DIGIT_CHARS + r"]+)的?",
        lambda m: "(" + cn_to_number(m.group(1)) + "/100)*"
        if m.group(0).endswith("的") else "(" + cn_to_number(m.group(1)) + "/100)", s,
    )

    # 普通分数：「二分之一」-> 1/2，「三分之四」-> 4/3（分子在后、分母在前）
    s = re.sub(
        r"([0-9" + _DIGIT_CHARS + r"]+)分之([0-9" + _DIGIT_CHARS + r"]+)",
        lambda m: "(" + cn_to_number(m.group(2)) + "/" + cn_to_number(m.group(1)) + ")",
        s,
    )

    # 后置开方：「九开方」「八十一开根号」-> sqrt(9) / sqrt(81)（先于前置函数词替换）
    s = re.sub(
        r"([0-9" + _DIGIT_CHARS + r"]+)(开平方|开根号|平方根|开方)",
        lambda m: "sqrt(" + cn_to_number(m.group(1)) + ")",
        s,
    )

    # 函数词（前置：「根号81」「开根号81」等）
    for word in _FUNC_WORDS:
        s = s.replace(word, "sqrt")

    # 运算符 / 括号
    s = _replace_longest(s, _OPS)

    # 疑问与口语填充
    s = _replace_longest(s, [(w, "") for w in _NOISE])
    return s


def to_expression(text: str) -> tuple[str, str]:
    """返回 (可求值表达式, 归一化文本)。失败抛 ParseError。"""
    norm = normalize_spoken(text)
    if not norm:
        raise ParseError("没有识别到算式内容")

    # 中文数字串 -> 阿拉伯数字
    def conv(m: re.Match) -> str:
        return cn_to_number(m.group(0))

    expr = _NUM_RE.sub(conv, norm)

    # sqrt 后紧跟裸数字时补括号：sqrt81 -> sqrt(81)
    expr = re.sub(r"sqrt(?!\()([0-9]+(?:\.[0-9]+)?)", r"sqrt(\1)", expr)

    expr = re.sub(r"\s+", "", expr)
    # 收紧中文残留后只剩允许字符
    allowed = r"[0-9a-z\.\+\-\*/%\^\(\)]"
    if re.search(r"[^" + allowed[1:-1] + r"]", expr, flags=re.I):
        bad = re.findall(r"[^" + allowed[1:-1] + r"]", expr, flags=re.I)
        raise ParseError(f"含有无法解析的字符: {''.join(sorted(set(bad)))} → {expr}")
    if not re.search(r"[0-9]", expr):
        raise ParseError(f"没有识别到数字 → {expr}")
    return expr, norm


if __name__ == "__main__":
    for t in ["一加一", "二十五加二十五", "680加三乘以80等于多少",
              "括号680加三回括号乘以80", "2500打八折再加上636",
              "126加上26加上355加上46减去500是多少", "百分之八十的200", "根号81加2的3次方"]:
        try:
            print(t, "=>", to_expression(t))
        except ParseError as e:
            print(t, "!!", e)
