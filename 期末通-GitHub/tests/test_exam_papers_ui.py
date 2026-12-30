# -*- coding: utf-8 -*-
"""
试卷与年份管理界面测试（独立临时目录，不触碰真实数据）。
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_exam_papers_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import course_service, paper_service, pdf_service, question_service  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _build_course():
    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page()
    pdf_bytes = doc.tobytes()
    doc.close()
    course = course_service.create_course(
        "试卷UI测试", "小白", 30, 2, 100, 85, [FakePDF("a.pdf", pdf_bytes)]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)
    page_rows = {
        1: ["一、选择题（每题3分）", "1. 第一题", "A. 甲", "B. 乙"],
        2: ["2. 第二题", "A. 丙", "B. 丁"],
        3: ["3. 第三题", "A. 戊", "B. 己"],
    }
    conn = database.get_connection()
    try:
        for page in pdf_service.list_pages(pdf_id):
            y = 40
            for i, text in enumerate(page_rows[page["page_no"]]):
                box = [[60, y], [900, y], [900, y + 28], [60, y + 28]]
                conn.execute(
                    "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) "
                    "VALUES (?,?,?,?,?)",
                    (page["id"], i, text, 0.99, json.dumps(box, ensure_ascii=False)),
                )
                y += 34
            conn.execute(
                "UPDATE pdf_pages SET ocr_status='done', ocr_text=? WHERE id=?",
                ("\n".join(page_rows[page["page_no"]]), page["id"]),
            )
        conn.commit()
    finally:
        conn.close()
    question_service.split_pdf(pdf_id)
    qs = question_service.list_questions(pdf_id)
    assert len(qs) == 3
    return course, pdf_id, qs


def _find_widget(collection, label):
    for w in collection:
        if getattr(w, "label", None) == label:
            return w
    raise AssertionError(f"未找到控件：{label}")


def _find_button(at, label):
    for b in at.button:
        if b.label == label:
            return b
    raise AssertionError(f"未找到按钮：{label}")


def _find_form_button(at, label):
    for b in at.form_submit_button:
        if b.label == label:
            return b
    raise AssertionError(f"未找到表单按钮：{label}")


def main():
    database.init_db()
    course, pdf_id, qs = _build_course()
    at = AppTest.from_file(os.path.join(config.BASE_DIR, "app.py"), default_timeout=120)
    at.run()
    at.session_state["page"] = "pdf_parse"
    at.session_state["current_course_id"] = course["id"]
    at.run()
    assert not at.exception, at.exception

    # 仍保持原 3 个顶层标签
    tab_nodes = [n for n in at._tree if getattr(n, "type", None) == "tab"]
    assert len(tab_nodes) == 3, f"应只有 3 个顶层标签，实际 {len(tab_nodes)}"

    # 旧题未归属提示
    warnings = "\n".join(w.value for w in at.warning)
    assert "尚未完成试卷归属整理" in warnings, warnings

    # 创建试卷：年份可选、起止页、备注
    _find_widget(at.text_input, "试卷名称 *").set_value("2023 年期末")
    _find_widget(at.text_input, "年份（可选）").set_value("2023")
    _find_widget(at.number_input, "起始页").set_value(1)
    _find_widget(at.number_input, "结束页").set_value(1)
    _find_widget(at.text_area, "备注（可选）").set_value("UI备注")
    _find_form_button(at, "创建试卷").click().run()
    assert not at.exception, at.exception
    papers = paper_service.list_papers(pdf_id)
    assert len(papers) == 1
    paper_id = papers[0]["id"]
    assert papers[0]["name"] == "2023 年期末"
    assert papers[0]["year"] == "2023"
    assert (papers[0]["page_start"], papers[0]["page_end"]) == (1, 1)
    assert papers[0]["notes"] == "UI备注"
    assert papers[0]["question_count"] == 0, "创建试卷不得自动关联题目"
    assert all(q["paper_id"] is None for q in question_service.list_questions(pdf_id))

    # 预览与批量关联入口
    assign_btn = _find_button(at, "仅关联未归属题目（1 道）")
    assign_btn.click().run()
    assert not at.exception, at.exception
    assert question_service.get_question(qs[0]["id"])["paper_id"] == paper_id
    assert question_service.get_question(qs[1]["id"])["paper_id"] is None
    assert question_service.get_question(qs[2]["id"])["paper_id"] is None

    # 编辑试卷信息
    _find_widget(at.text_input, "修改试卷名称").set_value("2023 年期末（A卷）")
    _find_widget(at.text_input, "修改年份（可留空）").set_value("2024")
    _find_widget(at.text_area, "修改备注（可选）").set_value("已修改")
    _find_form_button(at, "保存试卷信息").click().run()
    assert not at.exception, at.exception
    updated = paper_service.get_paper(paper_id)
    assert updated["name"] == "2023 年期末（A卷）"
    assert updated["year"] == "2024"
    assert updated["notes"] == "已修改"

    # 删除有题目的试卷：阻止并提示，题目不受影响
    _find_button(at, "删除空试卷").click().run()
    assert not at.exception, at.exception
    errors = "\n".join(e.value for e in at.error)
    assert "不能删除" in errors, errors
    assert paper_service.get_paper(paper_id) is not None
    assert question_service.get_question(qs[0]["id"])["paper_id"] == paper_id

    # 单题试卷归属：将第二题手动改属本试卷，再设为未归属
    question_select = _find_widget(at.selectbox, "选择题目查看 / 编辑")
    question_select.set_value(qs[1]["id"]).run()
    assert not at.exception, at.exception
    _find_widget(at.selectbox, "试卷归属").set_value(paper_id)
    _find_button(at, "保存试卷归属").click().run()
    assert not at.exception, at.exception
    assert question_service.get_question(qs[1]["id"])["paper_id"] == paper_id
    # 保存后重新选中同一题，再设为未归属
    _find_widget(at.selectbox, "选择题目查看 / 编辑").set_value(qs[1]["id"]).run()
    assert not at.exception, at.exception
    _find_widget(at.selectbox, "试卷归属").set_value(0)
    _find_button(at, "保存试卷归属").click().run()
    assert not at.exception, at.exception
    assert question_service.get_question(qs[1]["id"])["paper_id"] is None

    # 创建第二套试卷（重叠页码）应提示重叠；确认前批量按钮不可用
    _find_widget(at.text_input, "试卷名称 *").set_value("重叠卷")
    _find_widget(at.text_input, "年份（可选）").set_value("")
    _find_widget(at.number_input, "起始页").set_value(1)
    _find_widget(at.number_input, "结束页").set_value(2)
    _find_form_button(at, "创建试卷").click().run()
    assert not at.exception, at.exception
    assert len(paper_service.list_papers(pdf_id)) == 2
    warnings = "\n".join(w.value for w in at.warning)
    assert "重叠" in warnings, warnings
    assert any(
        "确认继续批量关联" in c.label for c in at.checkbox
    ), "重叠页码时应出现明确确认选项"

    # 原始 PDF/OCR 与题目仍在
    assert len(question_service.list_questions(pdf_id)) == 3
    assert len(pdf_service.list_pages(pdf_id)) == 3
    assert all(p["ocr_status"] == "done" for p in pdf_service.list_pages(pdf_id))
    print("EXAM PAPERS UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
