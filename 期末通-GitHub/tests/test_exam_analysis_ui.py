# -*- coding: utf-8 -*-
"""
考情分析页面与课程详情模块入口测试（独立临时数据库，Mock AI）。
"""
import json
import os
import shutil
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_exam_analysis_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    ai_service,
    analysis_service,
    api_settings_service,
    course_service,
    paper_service,
    question_service,
)
from streamlit.testing.v1 import AppTest  # noqa: E402


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_course(name, pages=5):
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()
    data = doc.tobytes()
    doc.close()
    course = course_service.create_course(
        name, "小白", 30, 2, 100, 85, [FakePDF(f"{name}.pdf", data)]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    return course, pdf_id


def _add_question(course_id, pdf_id, *, no, qtype, stem, score=None, paper_id=None, page_start=1, page_end=1, status="confirmed", content_status="valid", needs_review=0, order_index=1):
    conn = database.get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO questions
                (course_id, pdf_id, paper_name, year, question_no, question_type,
                 stem, options_json, score, page_start, page_end, image_region_json,
                 status, content_status, kp_ai_hash, paper_id, needs_review, order_index)
            VALUES (?, ?, '', '', ?, ?, ?, '[]', ?, ?, ?, '[]', ?, ?, NULL, ?, ?, ?)
            """,
            (
                course_id, pdf_id, no, qtype, stem, score, page_start, page_end,
                status, content_status, paper_id, needs_review, order_index,
            ),
        )
        qid = cur.lastrowid
        conn.commit()
        return qid
    finally:
        conn.close()


def _configure_api():
    api_settings_service.save_settings(
        "https://api.example.com/v1", "sk-analysis-ui-secret", "test-model", 32000
    )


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


def _build_full_course():
    course, pdf_id = _make_course("考情UI课程")
    p1 = paper_service.create_paper(
        course["id"], pdf_id, "2023年期末", year="2023", page_start=1, page_end=1
    )
    p2 = paper_service.create_paper(
        course["id"], pdf_id, "2024年期末", year="2024", page_start=2, page_end=3
    )
    q1 = _add_question(
        course["id"], pdf_id, no="1", qtype="计算题", stem="计算题题干：请写出完整过程。",
        score="10", paper_id=p1["id"], page_start=1, page_end=1, order_index=1,
    )
    question_service.add_manual_knowledge_point(q1, "定积分", "primary")
    q2 = _add_question(
        course["id"], pdf_id, no="2", qtype="证明题", stem="证明题题干：证明某结论。",
        score="8", paper_id=p2["id"], page_start=2, page_end=2, order_index=2,
    )
    question_service.add_manual_knowledge_point(q2, "定积分")
    question_service.add_manual_knowledge_point(q2, "证明方法")
    q3 = _add_question(
        course["id"], pdf_id, no="3", qtype="选择题", stem="选择题题干：选择正确选项。",
        score="2.5", paper_id=p2["id"], page_start=3, page_end=3, order_index=3,
    )
    question_service.add_manual_knowledge_point(q3, "概念辨析")
    return course, pdf_id


def main():
    database.init_db()
    _configure_api()
    course, pdf_id = _build_full_course()
    with patch.object(ai_service, "chat_completion", return_value="AI 通用解读：请优先复习定积分，注意数据限制。"):
        generated = analysis_service.generate_ai_interpretation(course["id"])
    assert generated["ai_status"] == "success"

    # 顶部导航：六个模块顺序固定
    at = AppTest.from_file(os.path.join(config.BASE_DIR, "app.py"), default_timeout=120)
    at.run()
    assert not at.exception, at.exception
    assert at.pills and at.pills[0].options == [
        "📖 我的课程", "📄 PDF解析", "🔍 考情分析", "🗓️ 复习计划",
        "🤖 AI教学", "⚡ 考前速记",
    ]

    # 选择课程后进入考情分析页面
    at.session_state["current_course_id"] = course["id"]
    at.session_state["page"] = "exam_analysis"
    at.run()
    assert not at.exception, at.exception
    assert at.header and at.header[0].value == "考情分析"
    subheaders = [s.value for s in at.subheader]
    for expected in (
        "1. 数据准备情况", "2. 题型分布", "3. 高频知识点",
        "4. 跨试卷、跨年份分析", "5. 分值分析", "6. AI 考情解读",
        "7. 复习建议", "8. 原题溯源",
    ):
        assert any(expected in s for s in subheaders), (expected, subheaders)
    assert any("AI 通用解读" in m.value for m in at.markdown), "应显示缓存的 AI 解读"
    assert len(at.dataframe) >= 4, "应包含题型/知识点/试卷/分值/溯源等表格"
    metric_labels = [m.label for m in at.metric]
    assert "课程题目总数" in metric_labels
    assert "符合分析条件的有效题目" in metric_labels

    # 原题溯源：选择知识点后展示关联有效题目
    trace_select = _find_widget(at.selectbox, "选择知识点查看关联题目")
    trace_select.set_value("定积分").run()
    assert not at.exception, at.exception
    captions = "\n".join(c.value for c in at.caption)
    assert "该知识点共关联 2 道题" in captions, captions

    # AI 失败：确定性统计仍显示，页面不报错，显示 AI 解读暂不可用
    course2, pdf2 = _make_course("AI失败UI课程")
    p2 = paper_service.create_paper(
        course2["id"], pdf2, "2024卷", year="2024", page_start=1, page_end=1
    )
    q2 = _add_question(
        course2["id"], pdf2, no="1", qtype="简答题", stem="有效题目标题",
        paper_id=p2["id"], order_index=1,
    )
    question_service.add_manual_knowledge_point(q2, "通用知识点")
    at2 = AppTest.from_file(os.path.join(config.BASE_DIR, "app.py"), default_timeout=120)
    at2.run()
    at2.session_state["page"] = "exam_analysis"
    at2.session_state["current_course_id"] = course2["id"]
    at2.run()
    assert not at2.exception, at2.exception
    with patch.object(
        ai_service, "chat_completion",
        side_effect=ai_service.AIServiceError("模拟接口失败"),
    ):
        _find_button(at2, "生成 AI 考情解读").click().run()
    assert not at2.exception, at2.exception
    error_text = "\n".join(e.value for e in at2.error)
    assert "AI 考情解读暂不可用" in error_text and "模拟接口失败" in error_text
    subheaders2 = [s.value for s in at2.subheader]
    assert any("题型分布" in s for s in subheaders2)
    assert any("高频知识点" in s for s in subheaders2)
    assert not any("AI 通用解读" in m.value for m in at2.markdown)

    # 情况 A：无有效题目时不显示考情结论与 AI 按钮
    course3, pdf3 = _make_course("无有效题UI课程")
    _add_question(
        course3["id"], pdf3, no="1", qtype="选择题", stem="尚未确认题",
        status="draft", order_index=1,
    )
    at3 = AppTest.from_file(os.path.join(config.BASE_DIR, "app.py"), default_timeout=120)
    at3.run()
    at3.session_state["page"] = "exam_analysis"
    at3.session_state["current_course_id"] = course3["id"]
    at3.run()
    assert not at3.exception, at3.exception
    warning_text = "\n".join(w.value for w in at3.warning)
    assert "没有符合分析条件的有效题目" in warning_text
    assert not any(b.label == "生成 AI 考情解读" for b in at3.button)
    assert not any("题型分布" in s.value for s in at3.subheader)
    print("EXAM ANALYSIS UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
