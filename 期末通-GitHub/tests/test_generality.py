# -*- coding: utf-8 -*-
"""
题目拆分的通用性测试（学科无关）。
- 题型关键词跨学科覆盖（理工/医学/文科/经管/语言）
- 五类学科场景的拆分与结构化
- 知识点多值存储、自定义题型、大题小问父子字段、置信度
不调用真实 OCR/AI，使用人工构造的通用样本。
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_generality")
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


def _make_pdf() -> bytes:
    doc = pymupdf.open()
    for _ in (1, 2):
        doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def _inject(pdf_id, page_no, lines):
    pages = pdf_service.list_pages(pdf_id)
    page = next(p for p in pages if p["page_no"] == page_no)
    conn = database.get_connection()
    conn.execute("DELETE FROM pdf_page_lines WHERE page_id = ?", (page["id"],))
    conn.execute(
        "UPDATE pdf_pages SET ocr_status='done', ocr_confidence=0.99, ocr_engine='test' WHERE id=?",
        (page["id"],),
    )
    y = 40
    for i, text in enumerate(lines):
        box = [[60, y], [600, y], [600, y + 28], [60, y + 28]]
        conn.execute(
            "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) VALUES (?, ?, ?, ?, ?)",
            (page["id"], i, text, 0.99, json.dumps(box, ensure_ascii=False)),
        )
        y += 34
    conn.commit()
    conn.close()


def test_type_keywords_cross_discipline() -> None:
    """题型关键词应覆盖多学科，而不是只覆盖物理。"""
    cases = [
        ("一、选择题", "选择题"),
        ("一、填空题", "填空题"),
        ("一、判断题", "判断题"),
        ("一、计算题（10分）", "计算题"),
        ("一、简答题", "简答题"),
        ("一、论述题", "论述题"),
        ("一、证明题", "证明题"),
        ("一、名词解释", "名词解释"),
        ("一、案例分析题", "案例分析题"),
        ("一、材料分析题", "案例分析题"),
        ("一、阅读理解", "阅读理解"),
        ("一、翻译", "翻译"),
        ("一、英译汉", "翻译"),
        ("一、写作", "写作"),
        ("一、辨析题", "辨析题"),
        ("一、综合题", "综合题"),
    ]
    for header, expected in cases:
        got = question_service._find_section_type(header)[0]
        assert got == expected, f"{header} 应识别为 {expected}，实际 {got}"


def test_split_covers_five_disciplines() -> None:
    """五类学科场景：理工/医学/文科/经管/语言。"""
    course = course_service.create_course(
        "通用测试", "小白", 30, 2, 100, 85, [FakePDF("generic.pdf", _make_pdf())]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)

    _inject(
        pdf_id,
        1,
        [
            "《跨学科综合测试》考试试卷",
            "一、计算题（10分）求函数 f(x)=x^2 的导数。（1）求一阶导数；（2）求二阶导数。",
            "二、名词解释（每题4分）",
            "1. 内环境",
            "2. 稳态",
            "三、论述题（每题10分）",
            "1. 试论述马克思主义的实践观点。",
            "四、案例分析题（每题10分）",
            "1. 结合材料分析该企业的经营战略。",
        ],
    )
    _inject(
        pdf_id,
        2,
        [
            "五、阅读理解（每题2分）",
            "1. 根据短文内容，选出正确答案。",
            "A. 正确",
            "B. 错误",
            "六、翻译（每题5分）",
            "1. 将下列句子翻译成中文。",
            "七、写作（20分）",
            "1. 请以“诚信”为题写一篇短文。",
        ],
    )

    summary = question_service.split_pdf(pdf_id)
    questions = question_service.list_questions(pdf_id)
    types = {q["question_type"] for q in questions}

    # 覆盖五类学科题型
    assert {"计算题", "名词解释", "论述题", "案例分析题", "阅读理解", "翻译", "写作"} <= types, types

    # 理工：大题含多个小问，不应被拆成多道计算题
    calc = [q for q in questions if q["question_type"] == "计算题"]
    assert len(calc) == 1, f"计算题含小问不应被拆成多道，实际 {len(calc)}"
    assert "（1）" in calc[0]["stem"] and "（2）" in calc[0]["stem"]
    assert calc[0]["question_no"] == "1"  # 中文序号“一”转题号

    # 阅读理解应保留选项，且不被误判为选择题
    reading = [q for q in questions if q["question_type"] == "阅读理解"][0]
    assert len(question_service.get_question_options(reading)) == 2

    # 分值/置信度/页码
    for q in questions:
        assert "confidence" in q and q["confidence"] is not None
        assert "parent_id" in q  # 大题小问父子字段已就绪
        assert q["page_start"] is not None and q["page_end"] is not None

    # 知识点多值存储
    qid = questions[0]["id"]
    question_service.set_knowledge_points(qid, ["导数", "微分", "导数"], source="manual")
    kps = question_service.get_knowledge_points(qid)
    assert [k["knowledge_point"] for k in kps] == ["导数", "微分"]

    # 自定义题型（不依赖固定枚举）
    q2 = questions[1]
    updated = question_service.update_question(q2["id"], question_type="名词解释", status="confirmed")
    assert updated["question_type"] == "名词解释"
    updated2 = question_service.update_question(q2["id"], question_type="诊断学名词解释", status="confirmed")
    assert updated2["question_type"] == "诊断学名词解释"  # 自由文本题型可保存

    assert summary["count"] == len(questions)
    print("五类学科拆分:", sorted(types))


def main() -> None:
    database.init_db()
    test_type_keywords_cross_discipline()
    test_split_covers_five_disciplines()
    print("GENERALITY TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
