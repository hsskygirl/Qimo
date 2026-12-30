# -*- coding: utf-8 -*-
"""
课程业务逻辑模块
封装课程的创建、查询、删除，以及真题 PDF 文件的本地保存。
"""
import os
import re
import shutil
import time
from datetime import date, datetime, timedelta

import config
from database import get_connection


def days_until_exam(exam_date, today=None) -> int | None:
    """根据实际考试日期动态计算剩余天数；exam_date 为空返回 None。

    考试日期是事实来源，剩余天数是动态推导值（随时间递减），
    绝不反向用「剩余天数」重推考试日期。
    """
    parsed = _parse_exam_date(exam_date)
    if parsed is None:
        return None
    base = _parse_exam_date(today) if today is not None else date.today()
    return (parsed - base).days


def _parse_exam_date(value):
    """把 date / datetime / ISO 字符串解析为 date；非法或空返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    return None


def _to_iso(exam_date):
    parsed = _parse_exam_date(exam_date)
    return parsed.isoformat() if parsed else None


def _with_exam_info(course: dict) -> dict:
    """为课程补充动态剩余天数与「考试日期是否已确认」。"""
    data = dict(course)
    exam = _parse_exam_date(data.get("exam_date"))
    if exam is not None:
        data["remaining_days"] = days_until_exam(exam)
        data["exam_date_confirmed"] = True
    else:
        # 旧数据仅有 days_until_exam，无真实考试日期：保留原值并标记待确认。
        data["remaining_days"] = data.get("days_until_exam")
        data["exam_date_confirmed"] = False
    return data


def _safe_filename(original_name: str) -> str:
    """把用户上传的文件名清洗成安全的文件名（去掉路径和非法字符）。"""
    name = os.path.basename(original_name)
    # 替换 Windows 文件系统中不允许出现的字符
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    return name


def list_courses() -> list:
    """返回所有课程（附带真题数量），按创建时间倒序排列。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT c.*,
                   (SELECT COUNT(*) FROM course_pdfs p WHERE p.course_id = c.id) AS pdf_count
            FROM courses c
            ORDER BY c.created_at DESC, c.id DESC
            """
        ).fetchall()
        return [_with_exam_info(dict(row)) for row in rows]
    finally:
        conn.close()


def get_course(course_id: int) -> dict | None:
    """根据 ID 查询单个课程，找不到时返回 None。"""
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT c.*,
                   (SELECT COUNT(*) FROM course_pdfs p WHERE p.course_id = c.id) AS pdf_count
            FROM courses c
            WHERE c.id = ?
            """,
            (course_id,),
        ).fetchone()
        return _with_exam_info(dict(row)) if row else None
    finally:
        conn.close()


def list_pdfs(course_id: int) -> list:
    """返回某门课程已上传的真题 PDF 记录（供后续 PDF 识别功能使用）。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM course_pdfs WHERE course_id = ? ORDER BY id ASC",
            (course_id,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def create_course(name, base_level, days, hours, total, target, pdf_files, *, exam_date=None) -> dict:
    """创建课程：先校验并保存真题 PDF，再写入数据库。

    exam_date 为实际考试日期（date / ISO 字符串，可选）。传入时作为事实来源，
    days_until_exam 由它动态计算；未传入（兼容旧调用/旧测试）时沿用 days。

    业务要求：必须上传至少 1 份、且每份至少 1 页的有效 PDF。
    校验全部通过后才落库；任何一步失败都会回滚数据库并清理已保存的文件，
    绝不留下不完整的课程记录。
    """
    from services import pdf_service  # 惰性导入，避免模块加载顺序问题

    config.ensure_dirs()
    exam = _parse_exam_date(exam_date)
    effective_days = max(1, days_until_exam(exam)) if exam is not None else int(days)
    exam_iso = _to_iso(exam)

    # 1. 校验 PDF：必须有至少一个文件，且每个都有效并至少 1 页。
    if not pdf_files:
        raise ValueError("请至少上传 1 份真题 PDF（每份至少 1 页）。")
    validated = []  # [(original_name, data_bytes)]
    for upload in pdf_files:
        original_name = getattr(upload, "name", None)
        data = upload.getvalue()
        result = pdf_service.validate_pdf_bytes(original_name, data)
        if not result["ok"]:
            raise ValueError(result["error"])
        validated.append((original_name, data))

    conn = get_connection()
    course_id = None
    try:
        # 2. 写入课程信息
        cur = conn.execute(
            """
            INSERT INTO courses
                (name, base_level, days_until_exam, exam_date,
                 daily_study_hours, total_score, target_score)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (name.strip(), base_level, effective_days, exam_iso,
             float(hours), float(total), float(target)),
        )
        course_id = cur.lastrowid

        # 3. 保存 PDF 文件到 data/uploads/<课程ID>/ 目录，并登记到数据库。
        #    文件名带时间戳 + 序号，保证同一课程内多份 PDF 互不覆盖。
        course_dir = os.path.join(config.UPLOAD_DIR, str(course_id))
        os.makedirs(course_dir, exist_ok=True)
        for idx, (original_name, data) in enumerate(validated, start=1):
            stored_name = f"{int(time.time() * 1000)}_{idx}_{_safe_filename(original_name)}"
            file_path = os.path.join(course_dir, stored_name)
            with open(file_path, "wb") as f:
                f.write(data)
            # 4. 在数据库中记录该 PDF 文件
            conn.execute(
                "INSERT INTO course_pdfs (course_id, original_name, stored_name) VALUES (?, ?, ?)",
                (course_id, original_name, stored_name),
            )

        conn.commit()
        return get_course(course_id)
    except Exception:
        conn.rollback()
        # 创建失败时清理已保存的文件，避免留下半成品
        if course_id is not None:
            shutil.rmtree(os.path.join(config.UPLOAD_DIR, str(course_id)), ignore_errors=True)
        raise
    finally:
        conn.close()


def update_course(course_id: int, name, base_level, days, hours, total, target, *, exam_date=None) -> dict | None:
    """编辑课程的基础信息（不修改 PDF、题目、知识点等关联数据）。"""
    exam = _parse_exam_date(exam_date)
    effective_days = max(1, days_until_exam(exam)) if exam is not None else int(days)
    exam_iso = _to_iso(exam)
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            UPDATE courses
            SET name = ?, base_level = ?, days_until_exam = ?, exam_date = ?,
                daily_study_hours = ?, total_score = ?, target_score = ?
            WHERE id = ?
            """,
            (name.strip(), base_level, effective_days, exam_iso,
             float(hours), float(total), float(target), course_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
        return get_course(course_id)
    finally:
        conn.close()


def set_course_exam_date(course_id: int, exam_date) -> dict | None:
    """为课程补录/确认真实考试日期，并同步更新 days_until_exam。"""
    exam = _parse_exam_date(exam_date)
    if exam is None:
        raise ValueError("考试日期无效。")
    effective_days = max(1, days_until_exam(exam))
    conn = get_connection()
    try:
        cur = conn.execute(
            "UPDATE courses SET exam_date = ?, days_until_exam = ? WHERE id = ?",
            (exam.isoformat(), effective_days, course_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_course(course_id)


def delete_course(course_id: int) -> None:
    """删除课程：同时删除数据库记录和本地 PDF 文件。"""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))
        conn.commit()
    finally:
        conn.close()
    shutil.rmtree(os.path.join(config.UPLOAD_DIR, str(course_id)), ignore_errors=True)
