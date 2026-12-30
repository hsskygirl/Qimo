# -*- coding: utf-8 -*-
"""
知识点识别与管理界面测试（独立临时数据目录，Mock AI，不触碰真实数据）。
验证：
- 题目面板展示知识点、来源、待确认/低置信度；
- 人工确认 AI 知识点、人工新增知识点；
- 批量识别入口存在，调用后显示成功/失败/跳过统计。
"""
import json
import os
import shutil
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_knowledge_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    ai_service,
    api_settings_service,
    course_service,
    pdf_service,
    question_service,
)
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
        "知识点UI测试", "小白", 30, 2, 100, 85, [FakePDF("a.pdf", pdf_bytes)]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)
    page = pdf_service.list_pages(pdf_id)[0]
    lines = [
        "一、简答题（每题5分）",
        "1. 有效确认题：求定积分",
        "2. draft题：不应识别",
    ]
    conn = database.get_connection()
    try:
        y = 40
        for i, text in enumerate(lines):
            box = [[60, y], [900, y], [900, y + 28], [60, y + 28]]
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
    question_service.update_question(qs[0]["id"], status="confirmed")
    question_service.add_manual_knowledge_point(qs[0]["id"], "人工展示点", "secondary")
    question_service.replace_ai_knowledge_points(
        qs[0]["id"],
        [
            {
                "knowledge_point": "AI待确认点",
                "importance": "primary",
                "confidence": 0.55,
            }
        ],
        "seed-hash",
    )
    return course, pdf_id, qs


def _find_text_input(at, label):
    for w in at.text_input:
        if getattr(w, "label", None) == label:
            return w
    raise AssertionError(f"未找到输入框：{label}")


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
    api_settings_service.save_settings(
        "https://api.example.com/v1", "sk-ui-secret-123", "test-model", 8000
    )
    state_before = question_service.get_question(qs[0]["id"])

    at = AppTest.from_file(os.path.join(config.BASE_DIR, "app.py"), default_timeout=120)
    at.run()
    at.session_state["page"] = "pdf_parse"
    at.session_state["current_course_id"] = course["id"]
    at.run()
    assert not at.exception, at.exception
    tab_nodes = [n for n in at._tree if getattr(n, "type", None) == "tab"]
    assert len(tab_nodes) == 3, f"应只有 3 个顶层标签，实际 {len(tab_nodes)}"

    # 入口与显示
    _find_button(at, "批量识别知识点")
    assert any("附带题目裁剪图" in c.label for c in at.checkbox)
    assert any("重新识别内容未变化的题目" in c.label for c in at.checkbox)
    markdown_text = "\n".join(m.value for m in at.markdown)
    assert "人工展示点" in markdown_text
    assert "AI待确认点" in markdown_text and "待人工确认" in markdown_text
    assert "低置信度" in markdown_text
    assert "来源：人工" in markdown_text and "来源：AI" in markdown_text
    _find_button(at, "确认该 AI 知识点")
    _find_button(at, "删除该知识点")
    _find_form_button(at, "保存修改（转为人工知识点）")
    _find_text_input(at, "新增人工知识点")
    _find_form_button(at, "添加人工知识点")

    # 人工确认 AI 知识点
    _find_button(at, "确认该 AI 知识点").click().run()
    assert not at.exception, at.exception
    kps = {k["knowledge_point"]: k for k in question_service.get_knowledge_points(qs[0]["id"])}
    assert kps["AI待确认点"]["source"] == "ai"
    assert kps["AI待确认点"]["verified"] is True
    assert kps["人工展示点"]["source"] == "manual"
    assert not any(b.label == "确认该 AI 知识点" for b in at.button)

    # 人工新增知识点
    _find_text_input(at, "新增人工知识点").set_value("UI人工新增点")
    _find_form_button(at, "添加人工知识点").click().run()
    assert not at.exception, at.exception
    kps = {k["knowledge_point"]: k for k in question_service.get_knowledge_points(qs[0]["id"])}
    assert "UI人工新增点" in kps
    assert kps["UI人工新增点"]["source"] == "manual"
    assert kps["UI人工新增点"]["verified"] is True

    # 批量识别（Mock AI）：只处理 1 道 confirmed 有效题，draft 不发送
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(messages)
        return json.dumps(
            {
                "knowledge_points": [
                    {
                        "knowledge_point": "批量AI知识点",
                        "importance": "primary",
                        "confidence": 0.92,
                    }
                ]
            },
            ensure_ascii=False,
        )

    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        _find_button(at, "批量识别知识点").click().run()
    assert not at.exception, at.exception
    assert len(calls) == 1, "只应请求已确认有效题"
    success_text = "\n".join(s.value for s in at.success)
    assert "知识点识别完成" in success_text
    assert "成功 1 道" in success_text
    assert "失败 0 道" in success_text
    assert "跳过 0 道" in success_text
    assert "另有 1 道未纳入" in success_text
    # AI 不覆盖人工/已确认知识点
    kps = {k["knowledge_point"]: k for k in question_service.get_knowledge_points(qs[0]["id"])}
    assert "批量AI知识点" in kps and kps["批量AI知识点"]["source"] == "ai"
    assert kps["批量AI知识点"]["verified"] is False
    assert kps["人工展示点"]["source"] == "manual" and kps["人工展示点"]["verified"]
    assert kps["UI人工新增点"]["source"] == "manual" and kps["UI人工新增点"]["verified"]
    assert kps["AI待确认点"]["verified"] is True
    # 原题目与 OCR 数据仍可用
    assert question_service.get_question(qs[0]["id"])["stem"] == state_before["stem"]
    assert len(pdf_service.list_page_lines(pdf_service.list_pages(pdf_id)[0]["id"])) == 3
    print("KNOWLEDGE POINTS UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
