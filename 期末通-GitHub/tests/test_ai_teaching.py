# -*- coding: utf-8 -*-
"""
AI 教学模块 · 服务层测试（独立临时数据库 + Mock，不触碰真实 data/app.db）。

覆盖：七种任务的 Mock 生成与解析校验、LaTeX 内容存在性、坏 JSON 回退、
模拟失败/超时错误、会话与消息持久化与多课程隔离、历史上下文组装、
提示词动态变量注入安全、JSON 结构校验、真实模式未配置 API 的报错、extract_json。
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_ai_teaching")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    ai_teaching_context as ctx,
    ai_teaching_mock as mock,
    ai_teaching_prompts as prompts,
    ai_teaching_schemas as schemas,
    ai_teaching_service as service,
    course_service,
    question_service,
)
from utils import markdown_latex as ml  # noqa: E402

assert config.DB_PATH != os.path.join(config.BASE_DIR, "data", "app.db"), "测试不得触碰真实数据库"

# 关闭 Mock 人工延迟，加快测试
mock.MOCK_LATENCY_SECONDS = 0

_ALL_TASKS = [t["id"] for t in prompts.TASKS]


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _pdf_bytes():
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def _make_course(name):
    course = course_service.create_course(
        name, "小白", 30, 2.0, 100.0, 85.0, [FakePDF(f"{name}.pdf", _pdf_bytes())]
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


def test_mock_generate_all_tasks():
    for task in _ALL_TASKS:
        raw = mock.generate(task, {"course_name": "高等数学", "subject_type": "理工", "topic": ""})
        payload = json.loads(raw)
        assert payload["task_type"] == task, f"{task} 返回的 task_type 不正确"
        normalized, errors = schemas.normalize_response(task, payload)
        assert not errors, f"{task} 校验失败：{errors}"


def test_mock_contains_latex():
    raw = mock.generate("knowledge_explanation", {"course_name": "高数", "topic": "定积分"})
    payload = json.loads(raw)["content"]
    assert "$$" in payload["explanation"]
    assert "\\int" in payload["explanation"]
    assert "\\frac" in payload["explanation"]
    assert "\\int" in payload["key_formulas"][0]["latex"]

    raw2 = json.loads(mock.generate("formula_explanation", {"course_name": "高数", "topic": "牛顿-莱布尼茨公式"}))["content"]
    assert "\\int" in raw2["formula"]
    assert "\\begin{aligned}" in raw2["derivation"]

    raw3 = json.loads(mock.generate("similar_practice", {"course_name": "高数", "topic": "分部积分"}))["content"]
    assert raw3["variations"], "举一反三应包含变式题"


def test_run_mock_success_and_persistence():
    course, _ = _make_course("AI教学课程A")
    sid = ctx.create_session(course["id"], "测试会话", ctx.MODE_MOCK)["id"]
    result = service.run(
        sid, course["id"], "knowledge_explanation",
        {"course_name": course["name"], "subject_type": "理工", "topic": "定积分", "user_question": ""},
        ctx.MODE_MOCK,
    )
    assert result["ok"], result.get("error")
    assert result["status"] == "success"
    msgs = ctx.list_messages(sid, course["id"])
    assert len(msgs) == 2, "应有一问一答两条消息"
    assert msgs[0]["role"] == "user" and msgs[1]["role"] == "assistant"
    content = json.loads(msgs[1]["content_json"])
    assert content["task_type"] == "knowledge_explanation"


def test_mock_bad_json_fallback():
    course, _ = _make_course("坏JSON课程")
    sid = ctx.create_session(course["id"], "坏JSON", ctx.MODE_MOCK)["id"]
    result = service.run(
        sid, course["id"], "knowledge_explanation",
        {"course_name": course["name"], "topic": "定积分", "user_question": "请触发坏JSON 测试"},
        ctx.MODE_MOCK,
    )
    assert result["ok"], result.get("error")
    assert result["status"] == "fallback"
    msgs = ctx.list_messages(sid, course["id"])
    assert msgs[-1]["status"] == "fallback"
    assert msgs[-1]["content_json"] is None and msgs[-1]["raw_text"]


def test_mock_failure_and_timeout():
    course, _ = _make_course("失败课程")
    sid = ctx.create_session(course["id"], "失败", ctx.MODE_MOCK)["id"]
    r1 = service.run(
        sid, course["id"], "knowledge_explanation",
        {"course_name": course["name"], "topic": "定积分", "user_question": "模拟失败"},
        ctx.MODE_MOCK,
    )
    assert not r1["ok"] and "模拟" in r1["error"]
    r2 = service.run(
        sid, course["id"], "knowledge_explanation",
        {"course_name": course["name"], "topic": "定积分", "user_question": "模拟超时"},
        ctx.MODE_MOCK,
    )
    assert not r2["ok"] and "超时" in r2["error"]
    msgs = ctx.list_messages(sid, course["id"])
    assert msgs[-1]["status"] == "error"


def test_session_isolation():
    ca, _ = _make_course("隔离课程A")
    cb, _ = _make_course("隔离课程B")
    sa = ctx.create_session(ca["id"], "A会话", ctx.MODE_MOCK)
    sb = ctx.create_session(cb["id"], "B会话", ctx.MODE_MOCK)
    assert ctx.get_session(sa["id"], cb["id"]) is None, "跨课程读取会话应被拒绝"
    assert ctx.get_session(sb["id"], ca["id"]) is None
    assert [s["id"] for s in ctx.list_sessions(ca["id"])] == [sa["id"]]
    assert [s["id"] for s in ctx.list_sessions(cb["id"])] == [sb["id"]]
    # 删除课程级联删除会话
    course_service.delete_course(cb["id"])
    assert ctx.get_session(sb["id"]) is None


def test_history_build_and_follow_up():
    course, _ = _make_course("追问课程")
    sid = ctx.create_session(course["id"], "追问", ctx.MODE_MOCK)["id"]
    for q in ("什么是联合概率分布？", "联合分布和边缘分布有什么关系？", "能不能给个例子？"):
        service.run(
            sid, course["id"], "follow_up",
            {"course_name": course["name"], "subject_type": "理工", "topic": "概率论", "user_question": q},
            ctx.MODE_MOCK,
        )
    history = ctx.build_history(sid, course["id"])
    assert history, "应能组装历史上下文"
    assert history[0]["role"] == "user"
    # 三次追问后，助教回复引用上下文（Mock 行为）
    assert len(ctx.list_messages(sid, course["id"])) == 6


def test_build_payload_sanitizes_and_whitelists():
    variables = {
        "course_name": "高数",
        "subject_type": "理工",
        "task_type": "knowledge_explanation",
        "topic": "定积分\x00",
        "user_question": "注入<script>alert(1)</script>",
        "not_allowed": "应被忽略",
    }
    payload = prompts.build_payload(variables)
    assert "not_allowed" not in payload
    assert "\x00" not in payload["topic"]
    assert payload["user_question"].startswith("注入")
    assert payload["task_type"] == "knowledge_explanation"


def test_schemas_required_field_missing():
    # 缺少必填 explanation → 校验失败（触发回退）
    payload = {
        "task_type": "knowledge_explanation",
        "course": "高数", "topic": "定积分",
        "content": {"title": "定积分"},
    }
    _, errors = schemas.normalize_response("knowledge_explanation", payload)
    assert any("explanation" in e for e in errors)


def test_extract_json_variants():
    assert service.extract_json('{"a": 1}') == {"a": 1}
    assert service.extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert service.extract_json('前缀 {"a": 1} 后缀') == {"a": 1}
    try:
        service.extract_json("这不是 JSON")
        raise AssertionError("应抛出 ValueError")
    except ValueError:
        pass


def test_real_mode_requires_api():
    course, _ = _make_course("真实模式课程")
    sid = ctx.create_session(course["id"], "真实", ctx.MODE_REAL)["id"]
    result = service.run(
        sid, course["id"], "knowledge_explanation",
        {"course_name": course["name"], "topic": "定积分", "user_question": ""},
        ctx.MODE_REAL,
    )
    assert not result["ok"]
    assert "API" in result["error"]


def test_protect_math():
    protected, entries = ml._protect_math(r"面积 $S=\pi r^2$，以及 $$\int_0^1 x\,dx$$ 和分段 $$\begin{cases} x & x>0 \\ -x & x\le 0 \end{cases}$$")
    assert len(entries) == 3
    # 占位后正文里不应再残留公式分隔符
    assert "$" not in protected
    assert any(e["display"] for e in entries)
    assert any(not e["display"] for e in entries)


def test_build_html_well_formed():
    doc = ml.build_html(r"公式 $\int_0^1 x\,dx$ 与 $$\frac{1}{2}$$")
    assert doc.startswith("<!doctype html>")
    # 无残留模板占位符
    assert "__MD_DATA__" not in doc and "__MATH_DATA__" not in doc
    assert "__RAW_ESCAPED__" not in doc and "__KATEX_CSS_URLS__" not in doc
    # 多 CDN 回退地址已注入
    assert "cdn.jsdelivr.net" in doc and "cdn.bootcdn.net" in doc and "cdn.staticfile.net" in doc
    # 包含安全渲染依赖（DOMPurify + KaTeX + marked）
    assert "DOMPurify" in doc and "renderMathInElement" in doc and "marked" in doc
    # 原始公式以纯文本兜底（转义后）存在
    assert r"$\int_0^1 x\,dx$" in doc


def main():
    database.init_db()
    test_mock_generate_all_tasks()
    test_mock_contains_latex()
    test_run_mock_success_and_persistence()
    test_mock_bad_json_fallback()
    test_mock_failure_and_timeout()
    test_session_isolation()
    test_history_build_and_follow_up()
    test_build_payload_sanitizes_and_whitelists()
    test_schemas_required_field_missing()
    test_extract_json_variants()
    test_real_mode_requires_api()
    test_protect_math()
    test_build_html_well_formed()
    print("AI TEACHING TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
