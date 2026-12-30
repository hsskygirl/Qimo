# -*- coding: utf-8 -*-
"""
一键清空待复核题目内容 测试
- 只处理当前课程、当前试卷的待复核题目
- 保留题号、题型、记录；不修改已确认题目；总数不变
- 清空正文/选项/分值/知识点；状态改为已确认；待复核数减少
- 后续 AI 分析过滤掉已清空的题目
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_clear_review")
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


def _inject(pdf_id) -> None:
    page = pdf_service.list_pages(pdf_id)[0]
    lines = [
        "一、选择题（每题3分）",
        "1. 题目一",
        "A. 甲",
        "B. 乙",
        "2. 题目二",
        "A. 丙",
        "B. 丁",
        "3. 题目三",
        "A. 戊",
        "B. 己",
    ]
    conn = database.get_connection()
    conn.execute("DELETE FROM pdf_page_lines WHERE page_id = ?", (page["id"],))
    conn.execute(
        "UPDATE pdf_pages SET ocr_status='done', ocr_confidence=0.99, ocr_engine='test' WHERE id=?",
        (page["id"],),
    )
    y = 40
    for i, text in enumerate(lines):
        box = [[60, y], [600, y], [600, y + 28], [60, y + 28]]
        conn.execute(
            "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) VALUES (?, ?, ?, ?, ?)",
            (page["id"], i, text, 0.99, json.dumps(box, ensure_ascii=False)),
        )
        y += 34
    conn.commit()
    conn.close()


def _make_course(name: str):
    course = course_service.create_course(
        name, "小白", 30, 2, 100, 85, [FakePDF(f"{name}.pdf", _make_pdf())]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)
    _inject(pdf_id)
    question_service.split_pdf(pdf_id)
    return course, pdf_id


def main() -> None:
    database.init_db()

    course, pdf_id = _make_course("清空测试")
    qs = question_service.list_questions(pdf_id)
    assert len(qs) == 3, len(qs)
    assert all(q["question_type"] == "选择题" for q in qs)

    # 设置状态：题1 已确认；题2、题3 待复核
    question_service.update_question(qs[0]["id"], status="confirmed")
    question_service.update_question(qs[1]["id"], status="needs_review")
    question_service.update_question(qs[2]["id"], status="needs_review")
    question_service.set_knowledge_points(qs[1]["id"], ["知识点A"])

    # 另一份试卷（范围校验）：一份待复核、一份已确认
    course2, pdf2 = _make_course("另一份")
    qs2 = question_service.list_questions(pdf2)
    question_service.update_question(qs2[0]["id"], status="needs_review")
    question_service.update_question(qs2[1]["id"], status="confirmed")

    result = question_service.clear_review_questions(pdf_id, course["id"])
    assert result["cleared"] == 2, result

    after = {q["id"]: q for q in question_service.list_questions(pdf_id)}
    assert len(after) == 3, "题目总数应保持不变"

    # 已确认题目不被修改
    assert after[qs[0]["id"]]["stem"] == qs[0]["stem"]
    assert after[qs[0]["id"]]["status"] == "confirmed"
    assert after[qs[0]["id"]]["needs_review"] == 0

    # 待复核题目被清空内容、保留题号题型、状态改为已确认
    for qid in (qs[1]["id"], qs[2]["id"]):
        q = after[qid]
        assert q["stem"] == ""
        assert question_service.get_question_options(q) == []
        assert q["score"] is None
        assert q["status"] == "confirmed"
        assert q["needs_review"] == 0
        assert q["question_no"] == next(x["question_no"] for x in qs if x["id"] == qid)
        assert q["question_type"] == "选择题"
    assert question_service.get_knowledge_points(qs[1]["id"]) == []

    # 数量变化：待复核 0，已确认 3
    needs_after = sum(1 for q in after.values() if q["needs_review"] or q["status"] == "needs_review")
    confirmed_after = sum(1 for q in after.values() if q["status"] == "confirmed")
    assert needs_after == 0, needs_after
    assert confirmed_after == 3, confirmed_after

    # 后续 AI 分析应忽略正文为空的题目
    analyzable = question_service.list_questions_for_analysis(pdf_id)
    assert len(analyzable) == 1 and analyzable[0]["id"] == qs[0]["id"]

    # 另一份试卷不受影响
    qs2_after = {q["id"]: q for q in question_service.list_questions(pdf2)}
    assert qs2_after[qs2[0]["id"]]["status"] == "needs_review"
    assert qs2_after[qs2[0]["id"]]["stem"] != ""
    assert qs2_after[qs2[1]["id"]]["status"] == "confirmed"

    print("CLEAR REVIEW TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
