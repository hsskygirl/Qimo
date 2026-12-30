# -*- coding: utf-8 -*-
"""
复习计划页面 UI 测试（独立临时数据库 + Mock AI，AppTest）。

覆盖：未选课程空状态、进入页面、创建计划、AI 生成→预览→启用、任务展示、
任务完成状态持久化、刷新后保留、多课程隔离。
"""
import json
import os
import shutil
import sys
from datetime import date, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_review_plan_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    ai_service,
    api_settings_service,
    course_service,
    question_service,
    review_plan_service as rps,
)
from streamlit.testing.v1 import AppTest  # noqa: E402

APP_PATH = os.path.join(config.BASE_DIR, "app.py")
assert config.DB_PATH != os.path.join(config.BASE_DIR, "data", "app.db")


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


def _configure_api():
    api_settings_service.save_settings(
        "https://api.example.com/v1", "sk-review-ui-secret", "test-model", 64000
    )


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


def _ai_json(question_id):
    d1 = (date.today() + timedelta(days=1)).isoformat()
    return json.dumps(
        {
            "summary": "s", "notes": [],
            "tasks": [
                {
                    "date": d1, "title": "复习导数", "goal": "掌握导数",
                    "duration_minutes": 60, "content": "看笔记", "method": "做题",
                    "knowledge_points": ["导数"], "question_ids": [question_id],
                }
            ],
        },
        ensure_ascii=False,
    )


def main():
    database.init_db()
    _configure_api()
    course, pdf = _make_course("复习UI课程")
    qid = _add_question(course["id"], pdf, no="1", qtype="计算题", stem="求导数")
    question_service.add_manual_knowledge_point(qid, "导数", "primary")

    at = AppTest.from_file(APP_PATH, default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]

    # 1. 未选课程空状态
    at.session_state["page"] = "review_plan"
    at.session_state["current_course_id"] = None
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("尚未选择课程" in i.value for i in at.info)

    # 2. 选课程后显示空状态 + 创建入口
    at.session_state["current_course_id"] = course["id"]
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(b.label == "➕ 创建复习计划" for b in at.button)
    assert any("还没有复习计划" in i.value for i in at.info)

    # 3. 通过表单创建计划
    _find_button(at, "➕ 创建复习计划").click().run()
    assert not at.exception, [e.value for e in at.exception]
    _find_widget(at.text_input, "计划名称 *").set_value("UI冲刺计划")
    _find_widget(at.date_input, "考试日期 *").set_value(date.today() + timedelta(days=15))
    _find_widget(at.number_input, "每天预计复习时长（分钟）*").set_value(120)
    _find_button(at, "创建计划").click().run()
    assert not at.exception, [e.value for e in at.exception]

    plans = rps.list_plans(course["id"])
    assert len(plans) == 1 and plans[0]["name"] == "UI冲刺计划"
    # 计划视图应显示 AI 生成入口（尚未生成）
    assert any(b.label == "🤖 AI 生成复习计划" for b in at.button)

    # 4. AI 生成 → 预览（不自动切换）
    with patch.object(ai_service, "chat_completion", return_value=_ai_json(qid)):
        _find_button(at, "🤖 AI 生成复习计划").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("计划草稿预览" in s.value for s in at.subheader)
    assert any("复习导数" in (m.value or "") for m in at.markdown)
    plan = rps.get_plan(plans[0]["id"], course["id"])
    assert plan["current_version_id"] is None, "生成不应自动切换当前版本"

    # 5. 启用此版本
    _find_button(at, "✅ 启用此版本").click().run()
    assert not at.exception, [e.value for e in at.exception]
    plan = rps.get_plan(plans[0]["id"], course["id"])
    assert plan["current_version_id"] is not None
    tasks = rps.list_tasks(plan["id"], None, course["id"])
    assert len(tasks) == 1 and tasks[0]["title"] == "复习导数"

    # 6. 任务完成状态通过 UI 勾选并持久化
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    cb = _find_widget(at.checkbox, "已完成")
    assert cb.value is False
    cb.set_value(True).run()
    assert not at.exception, [e.value for e in at.exception]
    assert rps.list_tasks(plan["id"], None, course["id"])[0]["is_completed"] is True

    # 7. 刷新后任务状态仍正确
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert rps.list_tasks(plan["id"], None, course["id"])[0]["is_completed"] is True
    assert _find_widget(at.checkbox, "已完成").value is True

    # 8. 切换课程：其他课程不混入
    course2, pdf2 = _make_course("隔离UI课程")
    _add_question(course2["id"], pdf2, no="1", qtype="选择题", stem="B课程题")
    at.session_state["current_course_id"] = course2["id"]
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("还没有复习计划" in i.value for i in at.info)
    md = "\n".join(m.value or "" for m in at.markdown)
    assert "UI冲刺计划" not in md, "其他课程计划不得混入"

    print("REVIEW PLAN UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
