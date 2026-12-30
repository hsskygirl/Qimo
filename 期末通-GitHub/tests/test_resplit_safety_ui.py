# -*- coding: utf-8 -*-
"""
重新拆题二次确认的界面测试（独立临时数据目录，不触碰真实数据）：
- 存在 confirmed 题目时点击「重新拆分全部题目」必须弹出明确说明的二次确认；
- 取消后旧题、人工确认内容与知识点保持不变；
- 明确确认后才整体替换，并显示替换结果与旧题保留说明。
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_resplit_ui")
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


def _build_course():
    doc = pymupdf.open()
    doc.new_page()
    pdf_bytes = doc.tobytes()
    doc.close()

    course = course_service.create_course(
        "重拆UI测试", "小白", 30, 2, 100, 85, [FakePDF("a.pdf", pdf_bytes)]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)
    page = pdf_service.list_pages(pdf_id)[0]
    lines = [
        "一、选择题（每题3分）",
        "1. 题目一",
        "A. 甲",
        "B. 乙",
        "2. 题目二",
        "A. 丙",
        "B. 丁",
    ]
    conn = database.get_connection()
    try:
        y = 40
        for i, text in enumerate(lines):
            box = [[60, y], [600, y], [600, y + 28], [60, y + 28]]
            conn.execute(
                "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) "
                "VALUES (?,?,?,?,?)",
                (page["id"], i, text, 0.99, json.dumps(box, ensure_ascii=False)),
            )
            y += 34
        conn.execute("UPDATE pdf_pages SET ocr_status='done' WHERE id=?", (page["id"],))
        conn.commit()
    finally:
        conn.close()
    question_service.split_pdf(pdf_id)
    qs = question_service.list_questions(pdf_id)
    assert len(qs) == 2
    question_service.update_question(
        qs[0]["id"], stem="人工确认题干UI", status="confirmed"
    )
    question_service.set_knowledge_points(qs[0]["id"], ["UI知识点"])
    return course, pdf_id, qs


def main():
    database.init_db()
    course, pdf_id, old_qs = _build_course()
    page_lines_before = len(pdf_service.list_page_lines(pdf_service.list_pages(pdf_id)[0]["id"]))

    at = AppTest.from_file(os.path.join(config.BASE_DIR, "app.py"), default_timeout=120)
    at.run()
    at.session_state["page"] = "pdf_parse"
    at.session_state["current_course_id"] = course["id"]
    at.run()
    assert not at.exception, at.exception

    # 仍保持外层 3 个标签
    tab_nodes = [n for n in at._tree if getattr(n, "type", None) == "tab"]
    assert len(tab_nodes) == 3, f"应只有 3 个顶层标签，实际 {len(tab_nodes)}"

    resplit_buttons = [b for b in at.button if b.label == "重新拆分全部题目"]
    assert resplit_buttons, "应存在重新拆分按钮"
    resplit_buttons[0].click().run()
    assert not at.exception, at.exception

    # 二次确认说明
    warnings = [w.value for w in at.warning]
    assert any("已确认" in w and "无法可靠判断" in w for w in warnings), warnings
    cancel = [b for b in at.button if b.label == "取消（保留旧题）"]
    confirm = [b for b in at.button if b.label == "确认替换全部题目"]
    assert cancel and confirm, "二次确认应同时提供取消与确认按钮"

    # 取消：旧题、人工确认内容、知识点、裁剪图保持不变
    cancel[0].click().run()
    assert not at.exception, at.exception
    after_cancel = {q["id"]: q for q in question_service.list_questions(pdf_id)}
    assert set(after_cancel) == {q["id"] for q in old_qs}
    assert after_cancel[old_qs[0]["id"]]["stem"] == "人工确认题干UI"
    assert after_cancel[old_qs[0]["id"]]["status"] == "confirmed"
    assert [
        x["knowledge_point"]
        for x in question_service.get_knowledge_points(old_qs[0]["id"])
    ] == ["UI知识点"]
    for q in old_qs:
        for reg in question_service.get_question_regions(q):
            if reg.get("crop"):
                assert os.path.isfile(question_service.get_crop_path(reg["crop"]))

    # 再次点击并明确确认：整体替换，显示替换结果
    resplit_buttons = [b for b in at.button if b.label == "重新拆分全部题目"]
    resplit_buttons[0].click().run()
    assert not at.exception, at.exception
    confirm = [b for b in at.button if b.label == "确认替换全部题目"]
    assert confirm
    confirm[0].click().run()
    assert not at.exception, at.exception

    success_text = "\n".join(s.value for s in at.success)
    assert "拆分完成" in success_text and "替换旧题" in success_text, success_text
    assert "旧题快照与裁剪图已保留" in success_text
    assert "原始 PDF、页面图片和逐行 OCR 数据未改动" in success_text

    new_qs = question_service.list_questions(pdf_id)
    assert len(new_qs) == 2
    assert old_qs[0]["id"] not in {q["id"] for q in new_qs}
    assert all(q["status"] == "draft" for q in new_qs)

    conn = database.get_connection()
    try:
        run = dict(
            conn.execute(
                "SELECT * FROM question_resplit_runs WHERE pdf_id = ? ORDER BY id DESC LIMIT 1",
                (pdf_id,),
            ).fetchone()
        )
    finally:
        conn.close()
    assert run["replaced_count"] == 2
    assert run["replaced_confirmed_count"] == 1
    assert run["confirmed_replacement"] == 1
    assert json.loads(run["new_question_ids_json"]) == [q["id"] for q in new_qs]
    assert (
        len(pdf_service.list_page_lines(pdf_service.list_pages(pdf_id)[0]["id"]))
        == page_lines_before
    )
    print("RESPLIT SAFETY UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
