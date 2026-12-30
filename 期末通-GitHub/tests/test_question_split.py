# -*- coding: utf-8 -*-
"""
题目拆分与结构化测试。
- 规则辅助函数测试（题号、选项、题型、分值、章节标题）
- 端到端拆分测试（注入 OCR 行，验证跨页、选项、分值和图片保留）
- 人工修改与重新拆分（不产生重复题目）
所有测试在独立测试数据目录中运行，不修改真实课程数据。
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_question")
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


def _make_two_page_pdf() -> bytes:
    doc = pymupdf.open()
    for i in (1, 2):
        page = doc.new_page()
        page.insert_text((72, 100), f"dummy page {i}", fontsize=16)
    data = doc.tobytes()
    doc.close()
    return data


def _inject_lines(pdf_id, page_no, lines):
    """把构造好的 OCR 行写入某页，模拟识别结果。"""
    pages = pdf_service.list_pages(pdf_id)
    page = next(p for p in pages if p["page_no"] == page_no)
    conn = database.get_connection()
    conn.execute("DELETE FROM pdf_page_lines WHERE page_id = ?", (page["id"],))
    text_joined = "\n".join(t for (t, _, _, _, _) in lines)
    conn.execute(
        "UPDATE pdf_pages SET ocr_status='done', ocr_text=?, ocr_confidence=0.99, ocr_engine='test' WHERE id=?",
        (text_joined, page["id"]),
    )
    for i, (text, x0, y0, x1, y1) in enumerate(lines):
        box = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        conn.execute(
            "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) VALUES (?, ?, ?, ?, ?)",
            (page["id"], i, text, 0.99, json.dumps(box, ensure_ascii=False)),
        )
    conn.commit()
    conn.close()


def test_helpers() -> None:
    assert question_service._find_section_type("二、计算题（4分）")[0] == "计算题"
    assert question_service._find_section_type("一、选择题")[0] == "选择题"
    assert question_service._find_section_type("八、简述题（5分）")[0] == "简答题"
    assert question_service._chinese_numeral_to_int("二") == 2
    assert question_service._chinese_numeral_to_int("八") == 8
    assert question_service._chinese_numeral_to_int("十") == 10
    assert question_service._match_option("（A）变化电场形成位移电流") == "A. 变化电场形成位移电流"
    assert question_service._match_option("(B)2H.") == "B. 2H."
    assert question_service._match_question_start("4.关于位移电流").group(1) == "4"
    assert question_service._strip_question_prefix("4.关于位移电流") == "关于位移电流"
    t, kw, idx = question_service._find_section_type("单项选择题（4分）一个电子")
    assert t == "选择题"
    assert question_service._strip_section_type("单项选择题（4分）一个电子", kw, idx) == "（4分）一个电子"
    assert question_service._looks_like_score_only("（每题2分，共12分）") is True
    assert question_service._looks_like_score_only("（4分）一个电子以速度v") is False
    assert question_service._extract_leading_score("（4分）一个电子") == ("4", "一个电子")


def test_split_end_to_end() -> None:
    course = course_service.create_course(
        "拆分测试课程",
        "小白",
        30,
        2,
        100,
        85,
        [FakePDF("paper.pdf", _make_two_page_pdf())],
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)

    _inject_lines(
        pdf_id,
        1,
        [
            ("2024—2025学年第1学期", 60, 40, 400, 70),
            ("《大学物理》考试试卷（A卷）", 60, 90, 400, 120),
            ("西南石油大学试卷", 60, 130, 300, 160),
            ("一、选择题（每小题3分，共6分）", 60, 200, 500, 230),
            ("1.一质点沿直线运动，其速度为v。", 60, 260, 600, 290),
            ("（A）速度不变", 60, 320, 400, 350),
            ("（B）速度增加", 60, 380, 400, 410),
            ("2.一物体做匀速圆周运动，下列说法正确的是", 60, 450, 700, 480),
            ("（A）加速度为零", 60, 510, 400, 540),
        ],
    )
    _inject_lines(
        pdf_id,
        2,
        [
            ("（B）加速度不为零", 60, 40, 400, 70),
            ("3.下列说法正确的是", 60, 120, 400, 150),
            ("（A）正确", 60, 180, 300, 210),
            ("二、计算题（4分）一个电子以速度v通过磁场", 60, 260, 700, 290),
            ("求电子所受洛伦兹力。", 60, 320, 400, 350),
        ],
    )

    summary = question_service.split_pdf(pdf_id)
    questions = question_service.list_questions(pdf_id)
    assert summary["count"] == 4, summary
    assert summary["types"].get("选择题") == 3, summary
    assert summary["types"].get("计算题") == 1, summary

    q1 = next(q for q in questions if q["question_type"] == "选择题" and q["question_no"] == "1")
    assert q1["question_type"] == "选择题"
    assert q1["score"] == "3"
    assert q1["year"] == "2024"
    assert q1["paper_name"] == "《大学物理》"
    assert len(question_service.get_question_options(q1)) == 2

    q2 = next(q for q in questions if q["question_type"] == "选择题" and q["question_no"] == "2")
    assert q2["page_start"] == 1 and q2["page_end"] == 2
    assert len(question_service.get_question_regions(q2)) == 2

    calc = [q for q in questions if q["question_type"] == "计算题"][0]
    assert calc["question_no"] == "2"
    assert calc["needs_review"] == 0
    assert calc["score"] == "4"
    assert "洛伦兹力" in calc["stem"]

    # 原题图片已生成
    for q in questions:
        for reg in question_service.get_question_regions(q):
            if reg.get("crop"):
                assert os.path.isfile(question_service.get_crop_path(reg["crop"]))

    # 重新拆分：不产生重复题目
    summary2 = question_service.split_pdf(pdf_id)
    assert summary2["count"] == 4
    assert len(question_service.list_questions(pdf_id)) == 4

    # 人工修改（重新拆分后 id 已更新，重新查询）
    questions = question_service.list_questions(pdf_id)
    q1 = next(q for q in questions if q["question_type"] == "选择题" and q["question_no"] == "1")
    qid = q1["id"]
    updated = question_service.update_question(
        qid,
        question_no="1",
        question_type="填空题",
        stem="改过的题干",
        score="6",
        status="confirmed",
    )
    assert updated["question_type"] == "填空题"
    assert updated["stem"] == "改过的题干"
    assert updated["score"] == "6"
    assert updated["needs_review"] == 0
    assert updated["status"] == "confirmed"


def main() -> None:
    database.init_db()
    test_helpers()
    test_split_end_to_end()
    print("QUESTION SPLIT TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
