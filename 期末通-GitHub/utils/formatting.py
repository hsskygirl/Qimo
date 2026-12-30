# -*- coding: utf-8 -*-
"""
通用格式化工具
"""


def fmt_number(value) -> str:
    """把数字格式化为友好的字符串：整数不带小数点，小数保留必要位数。"""
    try:
        f = float(value)
        return str(int(f)) if f.is_integer() else f"{f:g}"
    except (TypeError, ValueError):
        return str(value)
