# -*- coding: utf-8 -*-
"""安全表达式求值：递归下降解析器，不使用 eval，无代码注入风险。

支持 + - * / ^ ( ) 、百分比后缀 %、sqrt/sin/cos/tan/log/ln/abs/round/pow。
"""
from __future__ import annotations

import math
import re

__all__ = ["evaluate", "format_result", "EvalError"]


class EvalError(ValueError):
    pass


_TOKEN_RE = re.compile(
    r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z_]+)|(.))", re.S
)


def _tokenize(src: str) -> list[tuple[str, str]]:
    out = []
    for kind_fn, kind_name, kind_sym in _TOKEN_RE.findall(src):
        if kind_fn:
            out.append(("num", kind_fn))
        elif kind_name:
            out.append(("name", kind_name.lower()))
        elif kind_sym.strip():
            out.append(("sym", kind_sym))
        elif kind_sym:
            continue
    out.append(("eof", ""))
    return out


_FUNCS = {
    "sqrt": math.sqrt, "abs": abs, "sin": math.sin, "cos": math.cos,
    "tan": math.tan, "ln": math.log, "log": math.log10, "exp": math.exp,
    "round": round, "floor": math.floor, "ceil": math.ceil,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
}


class _Parser:
    def __init__(self, src: str, degrees: bool = True):
        self.tokens = _tokenize(src)
        self.pos = 0
        self.degrees = degrees

    @property
    def cur(self):
        return self.tokens[self.pos]

    def _take(self):
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def _expect(self, sym: str):
        if self.cur[0] != "sym" or self.cur[1] != sym:
            raise EvalError(f"期望 '{sym}'，实际 '{self.cur[1] or '结尾'}'")
        return self._take()

    def parse(self) -> float:
        if self.cur[0] == "eof":
            raise EvalError("表达式为空")
        val = self.expr()
        if self.cur[0] != "eof":
            raise EvalError(f"多余的字符: {self.cur[1]}")
        return val

    def expr(self) -> float:
        val = self.term()
        while self.cur == ("sym", "+") or self.cur == ("sym", "-"):
            op = self._take()[1]
            rhs = self.term()
            val = val + rhs if op == "+" else val - rhs
        return val

    def term(self) -> float:
        val = self.power()
        while self.cur[0] == "sym" and self.cur[1] in ("*", "/"):
            op = self._take()[1]
            rhs = self.power()
            if op == "/":
                if rhs == 0:
                    raise EvalError("除数不能为 0")
                val = val / rhs
            else:
                val = val * rhs
        return val

    def power(self) -> float:
        base = self.unary()
        if self.cur == ("sym", "^"):
            self._take()
            return base ** self.power()  # 右结合
        return base

    def unary(self) -> float:
        if self.cur == ("sym", "-"):
            self._take()
            return -self.unary()
        if self.cur == ("sym", "+"):
            self._take()
            return self.unary()
        return self.percent()

    def percent(self) -> float:
        val = self.primary()
        if self.cur == ("sym", "%"):
            self._take()
            val = val / 100
        return val

    def primary(self) -> float:
        kind, val = self.cur
        if kind == "num":
            self._take()
            return float(val)
        if kind == "name":
            name = self._take()[1]
            self._expect("(")
            args = [self.expr()]
            while self.cur == ("sym", ","):
                self._take()
                args.append(self.expr())
            self._expect(")")
            return self._call(name, args)
        if kind == "sym" and val == "(":
            self._take()
            inner = self.expr()
            self._expect(")")
            return inner
        raise EvalError(f"无法解析: {val or '结尾'}")

    def _call(self, name: str, args: list[float]) -> float:
        if name == "pow":
            if len(args) != 2:
                raise EvalError("pow 需要 2 个参数")
            return args[0] ** args[1]
        if name == "deg":
            return args[0] * 180 / math.pi
        if name == "rad":
            return args[0] * math.pi / 180
        fn = _FUNCS.get(name)
        if fn is None:
            raise EvalError(f"未知函数: {name}")
        if not args:
            raise EvalError(f"{name} 缺少参数")
        if self.degrees and name in ("sin", "cos", "tan"):
            args[0] = math.radians(args[0])
        try:
            if self.degrees and name in ("asin", "acos", "atan"):
                return math.degrees(fn(*args))
            return float(fn(*args))
        except (ValueError, OverflowError, TypeError) as e:
            raise EvalError(f"{name} 计算失败: {e}") from e


def evaluate(expr: str, degrees: bool = True) -> float:
    try:
        result = _Parser(expr, degrees=degrees).parse()
    except EvalError:
        raise
    except (OverflowError, ZeroDivisionError, ValueError) as e:
        raise EvalError(str(e)) from e
    if isinstance(result, complex) or math.isnan(result) or math.isinf(result):
        raise EvalError("结果不是有效数字")
    return result


def format_result(value: float, digits: int = 10) -> str:
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


if __name__ == "__main__":
    for e in ["1+1", "200*15%", "(680+3)*80", "sqrt(81)+2^3", "sin(30)", "2^3^2"]:
        try:
            print(e, "=", format_result(evaluate(e)))
        except EvalError as err:
            print(e, "!!", err)
