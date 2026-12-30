# -*- coding: utf-8 -*-
"""
表单校验模块
集中处理创建课程时的字段校验，返回错误信息列表。
"""
from datetime import date, datetime

from config import BASE_LEVELS


def validate_course_form(name, pdfs, base_level, days, hours, total, target) -> list:
    """校验创建课程表单，返回错误信息列表（空列表表示全部通过）。"""
    errors = []

    # 课程名称
    if not name or not name.strip():
        errors.append("请填写课程名称。")

    # 真题 PDF
    if not pdfs:
        errors.append("请至少上传 1 份历年真题 PDF。")
    else:
        for f in pdfs:
            if not f.name.lower().endswith(".pdf"):
                errors.append(f"「{f.name}」不是 PDF 文件，请重新选择。")

    # 基础水平
    if base_level not in BASE_LEVELS:
        errors.append("请选择基础水平。")

    # 距离考试天数：正整数
    if days is None:
        errors.append("请填写距离考试天数。")
    elif days <= 0:
        errors.append("距离考试天数必须大于 0。")
    elif int(days) != days:
        errors.append("距离考试天数必须是整数。")

    # 每日可投入学习时长
    if hours is None or hours <= 0:
        errors.append("每日可投入学习时长必须大于 0。")

    # 试卷总分
    if total is None or total <= 0:
        errors.append("试卷总分必须大于 0。")

    # 目标分数
    if target is None:
        errors.append("请填写目标分数。")
    elif target < 0:
        errors.append("目标分数不能是负数。")
    elif total is not None and total > 0 and target > total:
        errors.append(f"目标分数（{target}）不能超过试卷总分（{total}）。")

    return errors


def validate_exam_date(exam_date, today=None) -> str | None:
    """校验考试日期；返回中文错误信息，通过时返回 None。"""
    parsed = None
    if isinstance(exam_date, datetime):
        parsed = exam_date.date()
    elif isinstance(exam_date, date):
        parsed = exam_date
    elif isinstance(exam_date, str):
        text = exam_date.strip()
        if not text:
            return "请选择考试日期。"
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            return "考试日期格式不正确。"
    if parsed is None:
        return "请选择考试日期。"

    base = today.date() if isinstance(today, datetime) else (today or date.today())
    if parsed < base:
        return "考试日期不能早于今天。"
    return None
