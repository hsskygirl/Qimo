# -*- coding: utf-8 -*-
"""
重新拆题数据保护与题目分析准入规则测试。

测试全部在独立临时目录与临时 SQLite 中运行，不触碰真实 data/app.db、uploads 或图片。
覆盖：
- draft-only 重新拆题正常
- 存在 confirmed 题目时默认拒绝并完整保留旧数据
- 显式确认后整体替换、记录替换历史与旧题快照
- 拆分中途失败时数据库回滚、旧题/知识点/裁剪图完整保留
- 分析入口仅接纳 confirmed + 内容有效 + 题干非空
- 一键清空语义保持，但清空题不可进入分析
- 原始 PDF、页面图、OCR 数据及其他试卷不受影响
- 旧库增量迁移保留旧数据
- 课程管理基本流程正常
"""
import hashlib
import json
import os
import shutil
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_resplit_safety")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import course_service, pdf_service, question_service  # noqa: E402


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def _lines(question_count=3):
    rows = [("一、选择题（每题3分）", 60, 40, 600, 68)]
    y = 80
    for i in range(1, question_count + 1):
        rows.append((f"{i}. 题目{i}", 60, y, 600, y + 28))
        y += 34
        rows.append((f"A. 选项{i}甲", 60, y, 400, y + 28))
        y += 34
        rows.append((f"B. 选项{i}乙", 60, y, 400, y + 28))
        y += 40
    return rows


def _inject(pdf_id, rows):
    page = pdf_service.list_pages(pdf_id)[0]
    conn = database.get_connection()
    try:
        conn.execute("DELETE FROM pdf_page_lines WHERE page_id = ?", (page["id"],))
        conn.execute(
            "UPDATE pdf_pages SET ocr_status='done', ocr_text=?, ocr_confidence=0.99, "
            "ocr_engine='test' WHERE id=?",
            ("\n".join(r[0] for r in rows), page["id"]),
        )
        for i, (text, x0, y0, x1, y1) in enumerate(rows):
            box = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            conn.execute(
                "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (page["id"], i, text, 0.99, json.dumps(box, ensure_ascii=False)),
            )
        conn.commit()
    finally:
        conn.close()


def _make_course(name, question_count=3):
    course = course_service.create_course(
        name, "小白", 30, 2, 100, 85, [FakePDF(f"{name}.pdf", _make_pdf())]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)
    _inject(pdf_id, _lines(question_count))
    question_service.split_pdf(pdf_id)
    return course, pdf_id


def _questions(pdf_id):
    return question_service.list_questions(pdf_id)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _source_snapshot(pdf_id):
    """原始 PDF、页面图、OCR 页面/逐行数据的只读快照。"""
    rec = pdf_service.get_pdf_record(pdf_id)
    pdf_path = os.path.join(config.UPLOAD_DIR, str(rec["course_id"]), rec["stored_name"])
    pages = pdf_service.list_pages(pdf_id)
    page_snapshot = []
    lines_snapshot = []
    for page in pages:
        img = pdf_service.get_page_image_path(page)
        page_snapshot.append(
            {
                "id": page["id"],
                "page_no": page["page_no"],
                "image_path": page["image_path"],
                "ocr_status": page["ocr_status"],
                "ocr_text": page["ocr_text"],
                "ocr_confidence": page["ocr_confidence"],
                "image_sha": _sha256(img),
            }
        )
        lines_snapshot.extend(pdf_service.list_page_lines(page["id"]))
    return {
        "pdf_sha": _sha256(pdf_path),
        "pages": page_snapshot,
        "lines": lines_snapshot,
    }


def _history_count():
    conn = database.get_connection()
    try:
        return conn.execute("SELECT COUNT(*) FROM question_resplit_runs").fetchone()[0]
    finally:
        conn.close()


def _all_crop_rels(qs):
    rels = []
    for q in qs:
        for reg in question_service.get_question_regions(q):
            if reg.get("crop"):
                rels.append(reg["crop"])
    return rels


def test_draft_only_resplit_is_safe():
    _course, pdf_id = _make_course("draft重拆")
    before_qs = _questions(pdf_id)
    assert len(before_qs) == 3
    assert all(q["status"] == "draft" for q in before_qs)
    before_ids = [q["id"] for q in before_qs]
    before_source = _source_snapshot(pdf_id)
    before_crops = _all_crop_rels(before_qs)
    assert before_crops and all(
        os.path.isfile(question_service.get_crop_path(r)) for r in before_crops
    )
    history_before = _history_count()

    summary = question_service.split_pdf(pdf_id)
    after_qs = _questions(pdf_id)

    assert summary["count"] == 3
    assert summary["replaced_count"] == 3
    assert summary["replaced_confirmed"] == 0
    assert len(after_qs) == 3
    assert all(q["status"] == "draft" for q in after_qs)
    after_ids = [q["id"] for q in after_qs]
    assert set(after_ids).isdisjoint(before_ids)
    assert summary["new_question_ids"] == after_ids
    assert summary["replaced_question_ids"] == before_ids
    assert _history_count() == history_before + 1

    # 原始 PDF、页面图与 OCR 数据未改动；旧裁剪图仍保留
    assert _source_snapshot(pdf_id) == before_source
    assert all(os.path.isfile(question_service.get_crop_path(r)) for r in before_crops)
    assert all(
        os.path.isfile(question_service.get_crop_path(r))
        for r in _all_crop_rels(after_qs)
    )
    print("PASS draft-only resplit")


def test_confirmed_requires_explicit_confirmation_and_records_replacement():
    _course, pdf_id = _make_course("确认保护")
    _course2, other_pdf_id = _make_course("其他试卷")
    other_before = _questions(other_pdf_id)
    other_crops = _all_crop_rels(other_before)

    qs = _questions(pdf_id)
    confirmed_q = qs[0]
    question_service.update_question(
        confirmed_q["id"], stem="人工确认后的题干", score="9", status="confirmed"
    )
    question_service.set_knowledge_points(confirmed_q["id"], ["人工知识点"])
    confirmed_after_edit = question_service.get_question(confirmed_q["id"])
    before_qs = _questions(pdf_id)
    before_ids = [q["id"] for q in before_qs]
    before_crops = _all_crop_rels(before_qs)
    before_source = _source_snapshot(pdf_id)
    history_before = _history_count()

    # 未显式确认：必须拒绝，且旧数据一字节不动
    try:
        question_service.split_pdf(pdf_id)
        raise AssertionError("存在 confirmed 题目时未确认应拒绝重新拆分")
    except question_service.SplitConfirmationRequired as exc:
        assert exc.confirmed_count == 1
        assert exc.total_count == 3

    assert _questions(pdf_id) == before_qs
    assert question_service.get_question(confirmed_after_edit["id"]) == confirmed_after_edit
    assert [
        x["knowledge_point"]
        for x in question_service.get_knowledge_points(confirmed_after_edit["id"])
    ] == ["人工知识点"]
    assert _source_snapshot(pdf_id) == before_source
    assert _history_count() == history_before
    assert all(os.path.isfile(question_service.get_crop_path(r)) for r in before_crops)

    # 显式确认后整体替换，并记录旧题快照/新旧 ID 集合
    summary = question_service.split_pdf(pdf_id, allow_replace_confirmed=True)
    after_qs = _questions(pdf_id)
    assert summary["replaced_count"] == 3
    assert summary["replaced_confirmed"] == 1
    assert summary["confirmed_replacement"] is True
    assert summary["replaced_knowledge_points"] == 1
    assert summary["count"] == len(after_qs) == 3
    assert len(summary["new_question_ids"]) == 3
    assert set(q["id"] for q in after_qs) == set(summary["new_question_ids"])
    assert set(q["id"] for q in after_qs).isdisjoint(before_ids)

    conn = database.get_connection()
    try:
        run = dict(
            conn.execute(
                "SELECT * FROM question_resplit_runs WHERE id = ?", (summary["run_id"],)
            ).fetchone()
        )
    finally:
        conn.close()
    assert json.loads(run["replaced_question_ids_json"]) == before_ids
    assert json.loads(run["new_question_ids_json"]) == summary["new_question_ids"]
    assert run["replaced_confirmed_count"] == 1
    assert run["confirmed_replacement"] == 1
    snapshot = json.loads(run["old_snapshot_json"])
    old_confirmed = next(x for x in snapshot if x["question"]["id"] == confirmed_q["id"])
    assert old_confirmed["question"]["stem"] == "人工确认后的题干"
    assert old_confirmed["knowledge_points"][0]["knowledge_point"] == "人工知识点"

    # 原始数据与其他试卷不受影响，旧裁剪图保留
    assert _source_snapshot(pdf_id) == before_source
    assert _questions(other_pdf_id) == other_before
    assert all(os.path.isfile(question_service.get_crop_path(r)) for r in other_crops)
    assert all(os.path.isfile(question_service.get_crop_path(r)) for r in before_crops)
    assert all(
        os.path.isfile(question_service.get_crop_path(r))
        for r in _all_crop_rels(after_qs)
    )
    print("PASS confirmed protection and replacement history")


def test_failed_resplit_rolls_back_everything():
    _course, pdf_id = _make_course("失败回滚")
    qs = _questions(pdf_id)
    question_service.update_question(
        qs[0]["id"], stem="已确认不可丢", status="confirmed"
    )
    question_service.set_knowledge_points(qs[0]["id"], ["回滚知识点"])
    before_qs = _questions(pdf_id)
    before_kps = question_service.get_knowledge_points(qs[0]["id"])
    before_crops = _all_crop_rels(before_qs)
    before_source = _source_snapshot(pdf_id)
    history_before = _history_count()
    pdf_img_dir = os.path.join(config.DATA_DIR, "question_images", str(pdf_id))
    dirs_before = sorted(os.listdir(pdf_img_dir))

    original_insert = question_service._insert_question
    calls = {"n": 0}

    def failing_insert(conn, pdf_id_, course_id, q, page_start, page_end):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("模拟第二题写入失败")
        return original_insert(conn, pdf_id_, course_id, q, page_start, page_end)

    question_service._insert_question = failing_insert
    try:
        try:
            question_service.split_pdf(pdf_id, allow_replace_confirmed=True)
            raise AssertionError("模拟失败时不应成功")
        except RuntimeError as exc:
            assert "模拟第二题写入失败" in str(exc)
    finally:
        question_service._insert_question = original_insert

    # 旧题（含 confirmed、人工内容、知识点、裁剪图）完整保留；无半套新题
    assert _questions(pdf_id) == before_qs
    assert question_service.get_knowledge_points(qs[0]["id"]) == before_kps
    assert _history_count() == history_before
    assert _source_snapshot(pdf_id) == before_source
    assert all(os.path.isfile(question_service.get_crop_path(r)) for r in before_crops)
    assert sorted(os.listdir(pdf_img_dir)) == dirs_before, "失败后不应留下暂存裁剪目录"
    assert calls["n"] == 2
    print("PASS failed resplit rollback")


def test_analysis_filter_and_clear_review_semantics():
    _course, pdf_id = _make_course("分析过滤", question_count=5)
    qs = _questions(pdf_id)
    assert len(qs) == 5
    q0, q1, q2, q3, q4 = qs

    # q0：confirmed + 非空题干 -> 唯一可分析
    question_service.update_question(q0["id"], stem="有效确认题干", status="confirmed")
    # q2：先进待复核，再执行原有「一键清空」
    question_service.update_question(q2["id"], status="needs_review")
    question_service.set_knowledge_points(q2["id"], ["将被清理"])
    original_no, original_type = q2["question_no"], q2["question_type"]
    result = question_service.clear_review_questions(pdf_id)
    assert result["cleared"] == 1
    q2_after = question_service.get_question(q2["id"])
    assert q2_after is not None, "清空后题目记录必须仍存在"
    assert q2_after["stem"] == ""
    assert q2_after["status"] == "confirmed"
    assert q2_after["needs_review"] == 0
    assert q2_after["content_status"] == "cleared"
    assert q2_after["question_no"] == original_no
    assert q2_after["question_type"] == original_type
    assert question_service.get_knowledge_points(q2["id"]) == []
    # 未清空的其他已确认题目不受影响
    q0_after = question_service.get_question(q0["id"])
    assert q0_after["stem"] == "有效确认题干" and q0_after["status"] == "confirmed"

    # q1：待复核非空 -> 不可分析
    question_service.update_question(q1["id"], status="needs_review")
    # q3：confirmed 但只有空白字符 -> 不可分析
    question_service.update_question(q3["id"], stem="   \n\t", status="confirmed")
    # q4：保持 draft 非空 -> 不可分析

    all_after = _questions(pdf_id)
    assert len(all_after) == 5, "不得删除任何题目记录"
    analyzable = question_service.list_questions_for_analysis(pdf_id)
    assert [q["id"] for q in analyzable] == [q0["id"]], [q["id"] for q in analyzable]
    assert question_service.is_question_analyzable(q0_after) is True
    assert question_service.is_question_analyzable(q2_after) is False
    print("PASS analysis filter and clear-review semantics")


def test_legacy_database_incremental_migration():
    """模拟旧库（questions 无 content_status）升级：旧数据完整保留。"""
    legacy_dir = os.path.join(TEST_DIR, "legacy_migration")
    os.makedirs(legacy_dir, exist_ok=True)
    legacy_db = os.path.join(legacy_dir, "app.db")
    raw = sqlite3.connect(legacy_db)
    raw.executescript(
        """
        CREATE TABLE questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            pdf_id INTEGER NOT NULL,
            paper_name TEXT,
            year TEXT,
            question_no TEXT,
            question_type TEXT,
            stem TEXT,
            options_json TEXT,
            score TEXT,
            page_start INTEGER,
            page_end INTEGER,
            image_region_json TEXT,
            status TEXT NOT NULL DEFAULT 'draft',
            needs_review INTEGER NOT NULL DEFAULT 0,
            parent_id INTEGER,
            confidence REAL,
            order_index INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );
        INSERT INTO questions
            (course_id, pdf_id, question_no, question_type, stem, status, needs_review)
        VALUES
            (1, 1, '1', '选择题', '旧库有效已确认题', 'confirmed', 0),
            (1, 1, '2', '选择题', '', 'confirmed', 0),
            (1, 1, '3', '选择题', '旧库 draft 题', 'draft', 0);
        """
    )
    raw.commit()
    raw.close()

    old_db_path = config.DB_PATH
    config.DB_PATH = legacy_db
    try:
        database.init_db()
        conn = database.get_connection()
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM questions ORDER BY id").fetchall()]
            cols = [r[1] for r in conn.execute("PRAGMA table_info(questions)").fetchall()]
            has_runs = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='question_resplit_runs'"
            ).fetchone()
        finally:
            conn.close()
    finally:
        config.DB_PATH = old_db_path

    assert len(rows) == 3, "迁移不得删除旧题"
    assert rows[0]["stem"] == "旧库有效已确认题" and rows[0]["status"] == "confirmed"
    assert rows[1]["stem"] == "" and rows[1]["status"] == "confirmed"
    assert "content_status" in cols
    assert rows[0]["content_status"] == "valid"
    assert rows[1]["content_status"] == "cleared", "旧库中已确认但题干为空的题应标记为已清空"
    assert rows[2]["content_status"] == "valid"
    assert has_runs is not None
    # 旧库空题干题被明确标记为 cleared，且即使标记缺失也会被题干非空规则排除
    assert question_service.is_question_analyzable(rows[0]) is True
    assert question_service.is_question_analyzable(rows[1]) is False
    assert question_service.is_question_analyzable(rows[2]) is False
    print("PASS legacy incremental migration")


def test_course_management_still_works():
    course_a, pdf_a = _make_course("课程管理A")
    course_b, pdf_b = _make_course("课程管理B")
    assert len(course_service.list_courses()) >= 2
    assert course_service.get_course(course_a["id"])["name"] == "课程管理A"
    q_a_before = _questions(pdf_a)
    q_b_before = _questions(pdf_b)

    course_service.delete_course(course_b["id"])
    assert course_service.get_course(course_b["id"]) is None
    assert course_service.get_course(course_a["id"]) is not None
    assert _questions(pdf_a) == q_a_before
    assert not os.path.isdir(os.path.join(config.UPLOAD_DIR, str(course_b["id"])))
    # B 的数据库记录已级联删除；A 的题目与 PDF 仍可用
    conn = database.get_connection()
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM questions WHERE pdf_id = ?", (pdf_b,)
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM questions WHERE pdf_id = ?", (pdf_a,)
        ).fetchone()[0] == len(q_a_before)
        assert conn.execute(
            "SELECT COUNT(*) FROM course_pdfs WHERE course_id = ?", (course_b["id"],)
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM course_pdfs WHERE course_id = ?", (course_a["id"],)
        ).fetchone()[0] == 1
    finally:
        conn.close()
    print("PASS course management compatibility")


def main():
    database.init_db()
    test_draft_only_resplit_is_safe()
    test_confirmed_requires_explicit_confirmation_and_records_replacement()
    test_failed_resplit_rolls_back_everything()
    test_analysis_filter_and_clear_review_semantics()
    test_legacy_database_incremental_migration()
    test_course_management_still_works()
    print("RESPLIT SAFETY TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
