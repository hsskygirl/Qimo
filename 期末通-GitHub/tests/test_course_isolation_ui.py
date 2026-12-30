# -*- coding: utf-8 -*-
"""多课程数据隔离 UI 测试（独立临时数据库，不触碰真实数据）。

创建课程 A、B（不同的 PDF / 题目 / 知识点 / 试卷年份），依次切换 A → B → A，
验证 PDF 列表、题目数量、知识点、试卷年份与考情分析统计只显示当前课程数据，
严禁把上一门课程的数据混入新课程。
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_course_isolation_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import course_service, paper_service, question_service  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

APP_PATH = os.path.join(config.BASE_DIR, "app.py")


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_course(name, pdf_name):
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    course = course_service.create_course(
        name, "小白", 30, 2.0, 100.0, 85.0, [FakePDF(f"{pdf_name}.pdf", data)]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    return course, pdf_id


def _add_question(course_id, pdf_id, *, no, qtype, stem, paper_id=None, status="confirmed", order_index=1):
    conn = database.get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO questions
                (course_id, pdf_id, paper_name, year, question_no, question_type,
                 stem, options_json, score, page_start, page_end, image_region_json,
                 status, content_status, kp_ai_hash, paper_id, needs_review, order_index)
            VALUES (?, ?, '', '', ?, ?, ?, '[]', NULL, 1, 1, '[]', ?, 'valid', NULL, ?, 0, ?)
            """,
            (course_id, pdf_id, no, qtype, stem, status, paper_id, order_index),
        )
        qid = cur.lastrowid
        conn.commit()
        return qid
    finally:
        conn.close()


def _metric_value(at, label):
    for m in at.metric:
        if m.label == label:
            return m.value
    return None


def _df_text(at):
    parts = []
    for df in at.dataframe:
        try:
            parts.append(df.value.to_string(index=False))
        except Exception:  # noqa: BLE001
            parts.append(str(df.value))
    return "\n".join(parts)


def _goto(at, label):
    at.pills[0].select(label).run()
    assert not at.exception, [e.value for e in at.exception]


def _click_select_for(at, course_name):
    """按课程名定位其卡片上的「选择此课程」按钮并点击。"""
    # 课程卡片用 st.container(border=True) 包裹，卡片自身 markdown 恰好为标题一项；
    # 宿主容器会聚合全部嵌套 markdown，必须精确匹配单元素标题，避免误点宿主里的按钮。
    for container in at.container:
        md = [m.value for m in container.markdown]
        if md == [f"**{course_name}**"]:
            btn = [b for b in container.button if b.label == "选择此课程"]
            if btn:
                btn[0].click().run()
                assert not at.exception, [e.value for e in at.exception]
                return
    raise AssertionError(f"未找到课程「{course_name}」的「选择此课程」按钮")


def _assert_pdf_list(at, expect_pdf_name, forbid_pdf_name, step):
    selects = [s for s in at.selectbox if s.label == "选择要识别的 PDF"]
    assert selects, f"{step}：未找到 PDF 选择框"
    captions = "\n".join(c.value for c in at.caption)
    assert expect_pdf_name in captions, f"{step}：PDF 列表应包含 {expect_pdf_name}；实际 {captions}"
    assert forbid_pdf_name not in captions, f"{step}：PDF 列表混入了 {forbid_pdf_name}"


def _assert_analysis(at, expect, step):
    """expect: dict(total, valid, kp, year, forbid_kp, forbid_year)"""
    assert _metric_value(at, "课程题目总数") == str(expect["total"]), (
        f"{step}：课程题目总数应为 {expect['total']}，实际 {_metric_value(at, '课程题目总数')}"
    )
    assert _metric_value(at, "符合分析条件的有效题目") == str(expect["valid"]), (
        f"{step}：有效题目数应为 {expect['valid']}，实际 {_metric_value(at, '符合分析条件的有效题目')}"
    )
    df_text = _df_text(at)
    assert expect["kp"] in df_text, f"{step}：应显示知识点 {expect['kp']}"
    assert expect["forbid_kp"] not in df_text, f"{step}：混入了其他课程知识点 {expect['forbid_kp']}"
    assert expect["year"] in df_text, f"{step}：应显示年份 {expect['year']}"
    assert expect["forbid_year"] not in df_text, f"{step}：混入了其他课程年份 {expect['forbid_year']}"
    # 原题溯源下拉框只应包含当前课程的知识点
    trace = [s for s in at.selectbox if s.label == "选择知识点查看关联题目"]
    if trace:
        assert expect["kp"] in trace[0].options, f"{step}：溯源下拉框缺少 {expect['kp']}"
        assert expect["forbid_kp"] not in trace[0].options, f"{step}：溯源下拉框混入 {expect['forbid_kp']}"


def main():
    database.init_db()

    # 课程 A：2 题（1 有效），知识点 A，试卷年份 2023
    course_a, pdf_a = _make_course("隔离课程A", "课程A")
    pa = paper_service.create_paper(
        course_a["id"], pdf_a, "A卷2023", year="2023", page_start=1, page_end=1
    )
    qa1 = _add_question(course_a["id"], pdf_a, no="1", qtype="计算题", stem="A课程题目一", paper_id=pa["id"])
    question_service.add_manual_knowledge_point(qa1, "A专属知识点", "primary")
    _add_question(course_a["id"], pdf_a, no="2", qtype="选择题", stem="A课程题目二", status="draft", order_index=2)

    # 课程 B：3 题（2 有效），知识点 B，试卷年份 2024
    course_b, pdf_b = _make_course("隔离课程B", "课程B")
    pb = paper_service.create_paper(
        course_b["id"], pdf_b, "B卷2024", year="2024", page_start=1, page_end=1
    )
    qb1 = _add_question(course_b["id"], pdf_b, no="1", qtype="计算题", stem="B课程题目一", paper_id=pb["id"])
    question_service.add_manual_knowledge_point(qb1, "B专属知识点", "primary")
    qb2 = _add_question(course_b["id"], pdf_b, no="2", qtype="简答题", stem="B课程题目二", paper_id=pb["id"], order_index=2)
    question_service.add_manual_knowledge_point(qb2, "B专属知识点", "secondary")
    _add_question(course_b["id"], pdf_b, no="3", qtype="选择题", stem="B课程题目三", status="draft", order_index=3)

    at = AppTest.from_file(APP_PATH, default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["current_course_id"] is None

    expect_a = {
        "total": 2, "valid": 1, "kp": "A专属知识点", "year": "2023",
        "forbid_kp": "B专属知识点", "forbid_year": "2024",
    }
    expect_b = {
        "total": 3, "valid": 2, "kp": "B专属知识点", "year": "2024",
        "forbid_kp": "A专属知识点", "forbid_year": "2023",
    }

    # A → PDF 列表与考情分析
    _click_select_for(at, "隔离课程A")
    assert at.session_state["current_course_id"] == course_a["id"]
    _goto(at, "📄 PDF解析")
    _assert_pdf_list(at, "课程A.pdf", "课程B.pdf", "课程A PDF解析")
    _goto(at, "🔍 考情分析")
    _assert_analysis(at, expect_a, "课程A 考情分析")

    # A → B
    _goto(at, "📖 我的课程")
    _click_select_for(at, "隔离课程B")
    assert at.session_state["current_course_id"] == course_b["id"]
    _goto(at, "📄 PDF解析")
    _assert_pdf_list(at, "课程B.pdf", "课程A.pdf", "课程B PDF解析")
    _goto(at, "🔍 考情分析")
    _assert_analysis(at, expect_b, "课程B 考情分析")

    # B → A
    _goto(at, "📖 我的课程")
    _click_select_for(at, "隔离课程A")
    assert at.session_state["current_course_id"] == course_a["id"]
    _goto(at, "📄 PDF解析")
    _assert_pdf_list(at, "课程A.pdf", "课程B.pdf", "切回课程A PDF解析")
    _goto(at, "🔍 考情分析")
    _assert_analysis(at, expect_a, "切回课程A 考情分析")

    print("COURSE ISOLATION UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)

