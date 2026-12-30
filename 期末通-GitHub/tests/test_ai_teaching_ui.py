# -*- coding: utf-8 -*-
"""
AI 教学模块 · 页面 UI 测试（独立临时数据库 + Mock，AppTest）。

覆盖：未选课程空状态、进入页面渲染任务入口、选择任务、填写并发送（Mock 成功）、
会话与消息持久化、新对话重置、多课程隔离。
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_ai_teaching_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    ai_teaching_context as ctx,
    ai_teaching_mock as mock,
    course_service,
    question_service,
)
from streamlit.testing.v1 import AppTest  # noqa: E402

APP_PATH = os.path.join(config.BASE_DIR, "app.py")
assert config.DB_PATH != os.path.join(config.BASE_DIR, "data", "app.db")

mock.MOCK_LATENCY_SECONDS = 0


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_course(name):
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    course = course_service.create_course(
        name, "小白", 30, 2, 100, 85, [FakePDF(f"{name}.pdf", data)]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    return course, pdf_id


def _add_question(course_id, pdf_id, *, no, qtype, stem):
    conn = database.get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO questions
                (course_id, pdf_id, paper_name, year, question_no, question_type,
                 stem, options_json, score, page_start, page_end, image_region_json,
                 status, content_status, kp_ai_hash, paper_id, needs_review, order_index)
            VALUES (?, ?, '', '', ?, ?, ?, '[]', NULL, 1, 1, '[]', 'confirmed', 'valid', NULL, NULL, 0, 1)
            """,
            (course_id, pdf_id, no, qtype, stem),
        )
        qid = cur.lastrowid
        conn.commit()
        return qid
    finally:
        conn.close()


def _find_button(at, label):
    for b in at.button:
        if b.label == label:
            return b
    raise AssertionError(f"未找到按钮：{label}")


def _find_widget(collection, label):
    for w in collection:
        if getattr(w, "label", None) == label:
            return w
    raise AssertionError(f"未找到控件：{label}")


def _all_markdown(at):
    return "\n".join(m.value or "" for m in at.markdown)


def main():
    database.init_db()
    course, pdf = _make_course("AI教学UI课程")
    qid = _add_question(course["id"], pdf, no="1", qtype="计算题", stem="求定积分")
    question_service.add_manual_knowledge_point(qid, "定积分", "primary")

    at = AppTest.from_file(APP_PATH, default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]

    # 1. 未选课程空状态
    at.session_state["page"] = "ai_teaching"
    at.session_state["current_course_id"] = None
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("尚未选择课程" in i.value for i in at.info)

    # 2. 选课程后渲染页面与任务入口
    at.session_state["current_course_id"] = course["id"]
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("知识点讲解" in b.label for b in at.button)
    assert "AI 教学" in _all_markdown(at)

    # 3. 填写并发送（Mock 成功）
    _find_widget(at.text_input, "知识点 / 主题").set_value("定积分")
    _find_widget(at.text_area, "你的疑问").set_value("什么是定积分？")
    _find_button(at, "🚀 发送问题").click().run()
    assert not at.exception, [e.value for e in at.exception]
    md = _all_markdown(at)
    assert "核心概念" in md, "应渲染知识点讲解的结构化内容"

    # 会话与消息已持久化
    sessions = ctx.list_sessions(course["id"])
    assert len(sessions) == 1, "应创建 1 个会话"
    msgs = ctx.list_messages(sessions[0]["id"], course["id"])
    assert len(msgs) == 2 and msgs[1]["status"] == "success"

    # 4. 新对话重置（历史仍保留，但当前会话清空）
    _find_button(at, "➕ 新对话").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert "你好，我是你的 AI 教学助手" in _all_markdown(at)
    assert len(ctx.list_sessions(course["id"])) == 1, "新对话不应删除历史会话"

    # 5. 切换课程：其他课程的会话不混入
    course2, pdf2 = _make_course("AI教学隔离UI课程")
    _add_question(course2["id"], pdf2, no="1", qtype="选择题", stem="B课程题")
    at.session_state["current_course_id"] = course2["id"]
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(ctx.list_sessions(course2["id"])) == 0
    assert "你好，我是你的 AI 教学助手" in _all_markdown(at)

    print("AI TEACHING UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
