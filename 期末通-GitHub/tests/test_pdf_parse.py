# -*- coding: utf-8 -*-
"""
PDF 提取与 OCR 测试（全部使用合成 PDF + 独立临时数据库，不依赖、不读写真实
data/app.db 与 data/uploads）。

- 合成 PDF 完整流程：提取图片、OCR、保存文字/坐标、失败复核、避免重复生成
- 识别失败/空结果标记待复核且不编造文字
- 多页合成 PDF：单页解析；可选环境变量 RUN_FULL_OCR=1 时做完整多页解析
"""
import json
import os
import shutil
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_pdf")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)
assert config.DB_PATH != os.path.join(config.BASE_DIR, "data", "app.db"), "测试不得触碰真实数据库"

import database  # noqa: E402
from services import course_service, ocr_service, pdf_service  # noqa: E402


class FakePDF:
    """模拟上传的 PDF 文件对象。"""

    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_synthetic_pdf() -> bytes:
    """用 PyMuPDF 生成两页简单可 OCR 的测试 PDF。"""
    doc = pymupdf.open()
    for i in (1, 2):
        page = doc.new_page()
        page.insert_text((72, 100), f"Final Exam 2024 Page {i}", fontsize=28)
        page.insert_text((72, 170), "Question 1: What is 2 + 2?", fontsize=18)
        page.insert_text((72, 240), "Answer: 4", fontsize=18)
    data = doc.tobytes()
    doc.close()
    return data


def _make_multi_page_pdf(n_pages: int = 3) -> bytes:
    """用 PyMuPDF 生成多页可 OCR 的测试 PDF（页数由测试自身决定）。"""
    doc = pymupdf.open()
    for i in range(1, n_pages + 1):
        page = doc.new_page()
        page.insert_text((72, 100), f"Final Exam 2024 Page {i}", fontsize=28)
        page.insert_text((72, 170), f"Question {i}: What is {i} plus {i}?", fontsize=18)
        page.insert_text((72, 240), f"Answer: {i + i}", fontsize=18)
    data = doc.tobytes()
    doc.close()
    return data


def test_synthetic_full_flow() -> None:
    """合成 PDF 完整流程 + 不重复生成图片 + 已识别页面跳过。"""
    course = course_service.create_course(
        "合成测试课程",
        "小白",
        30,
        2,
        100,
        85,
        [FakePDF("synthetic.pdf", _make_synthetic_pdf())],
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]

    assert pdf_service.get_pdf_page_count(pdf_id) == 2

    summary = pdf_service.parse_pdf(pdf_id)
    assert summary["total"] == 2, summary
    assert summary["done"] == 2, summary
    assert summary["failed"] == 0, summary

    pages = pdf_service.list_pages(pdf_id)
    assert len(pages) == 2
    for page in pages:
        assert page["ocr_status"] == "done"
        assert page["ocr_text"]
        assert (page["ocr_engine"] or "").startswith("rapidocr")
        img_path = pdf_service.get_page_image_path(page)
        assert os.path.isfile(img_path) and os.path.getsize(img_path) > 0
        lines = pdf_service.list_page_lines(page["id"])
        assert lines
        box = json.loads(lines[0]["box_json"])
        assert len(box) == 4

    all_text = "\n".join(p["ocr_text"] for p in pages)
    assert any(k in all_text for k in ("2024", "Final", "Question", "Exam"))

    # 再次生成图片：应全部复用，不重复生成
    mtimes = {
        p["page_no"]: os.path.getmtime(pdf_service.get_page_image_path(p)) for p in pages
    }
    info = pdf_service.ensure_page_images(pdf_id)
    assert info["rendered"] == 0, info
    assert info["skipped"] == 2, info
    for p in pages:
        assert os.path.getmtime(pdf_service.get_page_image_path(p)) == mtimes[p["page_no"]]

    # 再次解析：已成功的页面默认跳过
    summary2 = pdf_service.parse_pdf(pdf_id)
    assert summary2["skipped"] == 2, summary2


def test_failure_marks_review() -> None:
    """识别异常或空结果时：保留原图、标记待复核、不编造文字。"""
    course = course_service.create_course(
        "失败测试课程",
        "小白",
        30,
        2,
        100,
        85,
        [FakePDF("synthetic2.pdf", _make_synthetic_pdf())],
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]

    with patch(
        "services.pdf_service.ocr_service.ocr_image",
        side_effect=ocr_service.OCRError("模拟失败"),
    ):
        summary = pdf_service.parse_pdf(pdf_id)
    assert summary["failed"] == 2, summary
    pages = pdf_service.list_pages(pdf_id)
    for page in pages:
        assert page["ocr_status"] == "failed"
        assert "待人工复核" in (page["error_message"] or "")
        assert os.path.isfile(pdf_service.get_page_image_path(page))  # 原图保留
        assert pdf_service.list_page_lines(page["id"]) == []

    # 空结果同样标记为待复核，且不编造内容
    with patch(
        "services.pdf_service.ocr_service.ocr_image",
        return_value={"lines": [], "average_confidence": 0.0, "elapsed": 0.0},
    ):
        summary = pdf_service.parse_pdf(pdf_id)
    assert summary["failed"] == 2, summary
    for page in pdf_service.list_pages(pdf_id):
        assert page["ocr_status"] == "failed"
        assert (page["ocr_text"] or "") == ""


def test_single_page_and_optional_full() -> None:
    """多页合成 PDF：单页解析；可选环境变量 RUN_FULL_OCR=1 时做完整多页解析。"""
    page_count = 3
    course = course_service.create_course(
        "多页合成测试课程",
        "小白",
        30,
        2,
        100,
        85,
        [FakePDF("multi.pdf", _make_multi_page_pdf(page_count))],
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]

    # 页数由测试自身生成的合成 PDF 决定，不依赖外部真实文件或历史课程
    assert pdf_service.get_pdf_page_count(pdf_id) == page_count

    # 单页解析（仅第 1 页）
    summary = pdf_service.parse_pdf(pdf_id, page_numbers=[1])
    assert summary["total"] == 1, summary
    assert summary["done"] == 1, summary

    pages = pdf_service.list_pages(pdf_id)
    assert len(pages) == page_count
    page1 = pages[0]
    assert page1["ocr_status"] == "done"
    assert "2024" in (page1["ocr_text"] or "")
    lines = pdf_service.list_page_lines(page1["id"])
    assert len(lines) >= 1
    assert json.loads(lines[0]["box_json"])

    if os.environ.get("RUN_FULL_OCR") == "1":
        summary_full = pdf_service.parse_pdf(pdf_id)
        assert summary_full["done"] + summary_full["skipped"] == page_count, summary_full
        for p in pdf_service.list_pages(pdf_id):
            assert p["ocr_status"] in ("done", "review")
            assert os.path.isfile(pdf_service.get_page_image_path(p))
        print(
            "合成 PDF 完整多页 OCR 完成：",
            {k: summary_full[k] for k in ("done", "skipped", "review", "failed")},
        )
    else:
        print("合成 PDF 单页 OCR 通过（设置 RUN_FULL_OCR=1 可跑完整多页）")


def main() -> None:
    database.init_db()
    test_synthetic_full_flow()
    test_failure_marks_review()
    test_single_page_and_optional_full()
    print("PDF PARSE TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
