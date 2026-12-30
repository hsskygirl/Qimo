# -*- coding: utf-8 -*-
"""
一键清空待复核题目内容 —— 界面测试
- 验证 PDF 解析页面不再有嵌套 st.tabs（只有顶部 3 个标签）
- 验证「一键清空待复核题目内容」按钮、二次确认弹窗与清空结果
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_clear_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import course_service, pdf_service, question_service  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def main() -> None:
    doc = pymupdf.open()
    doc.new_page()
    pdf_bytes = doc.tobytes()
    doc.close()

    database.init_db()
    course = course_service.create_course(
        "清空UI测试", "小白", 30, 2, 100, 85, [FakePDF("a.pdf", pdf_bytes)]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)
    page = pdf_service.list_pages(pdf_id)[0]
    lines = ["一、选择题（每题3分）", "1. 题目一", "A. 甲", "B. 乙", "2. 题目二", "A. 丙", "B. 丁"]
    conn = database.get_connection()
    y = 40
    for i, t in enumerate(lines):
        box = [[60, y], [600, y], [600, y + 28], [60, y + 28]]
        conn.execute(
            "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) VALUES (?,?,?,?,?)",
            (page["id"], i, t, 0.99, json.dumps(box, ensure_ascii=False)),
        )
        y += 34
    conn.execute("UPDATE pdf_pages SET ocr_status='done' WHERE id=?", (page["id"],))
    conn.commit()
    conn.close()

    question_service.split_pdf(pdf_id)
    qs = question_service.list_questions(pdf_id)
    assert len(qs) == 2
    question_service.update_question(qs[0]["id"], status="confirmed")
    question_service.update_question(qs[1]["id"], status="needs_review")

    at = AppTest.from_file(os.path.join(config.BASE_DIR, "app.py"), default_timeout=120)
    at.run()
    at.session_state["page"] = "pdf_parse"
    at.session_state["current_course_id"] = course["id"]
    at.run()
    assert not at.exception, at.exception

    # 只有外层 3 个标签，不再嵌套内层 st.tabs
    tab_nodes = [n for n in at._tree if getattr(n, "type", None) == "tab"]
    assert len(tab_nodes) == 3, f"应只有 3 个顶层标签，实际 {len(tab_nodes)}"

    clear_buttons = [b for b in at.button if b.label == "一键清空待复核题目内容"]
    assert clear_buttons, "应存在一键清空按钮"
    clear_buttons[0].click().run()
    assert not at.exception, at.exception

    # 弹出二次确认
    assert any("待复核" in w.value for w in at.warning), "应弹出确认说明"
    confirm = [b for b in at.button if b.label == "确认清空"]
    assert confirm, "应存在确认清空按钮"
    confirm[0].click().run()
    assert not at.exception, at.exception

    after = {q["id"]: q for q in question_service.list_questions(pdf_id)}
    assert len(after) == 2, "题目总数应保持不变"
    assert after[qs[0]["id"]]["stem"] == qs[0]["stem"], "已确认题目不应被修改"
    assert after[qs[0]["id"]]["status"] == "confirmed"
    assert after[qs[1]["id"]]["stem"] == "", "待复核题目正文应被清空"
    assert after[qs[1]["id"]]["status"] == "confirmed"
    assert after[qs[1]["id"]]["needs_review"] == 0
    assert after[qs[1]["id"]]["question_no"] == qs[1]["question_no"]
    assert after[qs[1]["id"]]["question_type"] == qs[1]["question_type"]
    # 清空后按钮消失（待复核为 0）
    assert not any(b.label == "一键清空待复核题目内容" for b in at.button)

    print("CLEAR REVIEW UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
