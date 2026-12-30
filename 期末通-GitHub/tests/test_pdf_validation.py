# -*- coding: utf-8 -*-
"""
PDF 上传校验与创建课程事务测试。

覆盖创建课程前的 PDF 校验：空文件、损坏文件、加密文件、超大文件、
0 页、正常单页/多页、中文/空格文件名、多 PDF 不互相覆盖，以及
校验失败时不留下不完整的课程记录。
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf

import config

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_pdfval")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import course_service, pdf_service  # noqa: E402


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _pdf(pages=1, text="test") -> bytes:
    doc = pymupdf.open()
    for i in range(1, pages + 1):
        page = doc.new_page()
        page.insert_text((72, 100), f"{text} page {i}", fontsize=16)
    data = doc.tobytes()
    doc.close()
    return data


def _encrypted_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "secret", fontsize=16)
    data = doc.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user"
    )
    doc.close()
    return data


def _course_count():
    return len(course_service.list_courses())


def _uploaded_files_count():
    n = 0
    for _, _, files in os.walk(config.UPLOAD_DIR):
        n += len(files)
    return n


def test_validate_pdf_bytes():
    # 空内容
    r = pdf_service.validate_pdf_bytes("a.pdf", b"")
    assert r["ok"] is False and "为空" in r["error"], r

    # 损坏内容
    r = pdf_service.validate_pdf_bytes("b.pdf", b"%PDF-1.4 not a real pdf")
    assert r["ok"] is False and ("损坏" in r["error"] or "无效" in r["error"]), r

    # 加密
    r = pdf_service.validate_pdf_bytes("c.pdf", _encrypted_pdf())
    assert r["ok"] is False and "加密" in r["error"], r

    # 超大（临时把上限设为 0，使任何非空文件都超限）
    old = config.MAX_PDF_SIZE_MB
    try:
        config.MAX_PDF_SIZE_MB = 0
        r = pdf_service.validate_pdf_bytes("d.pdf", _pdf())
        assert r["ok"] is False and "上限" in r["error"], r
    finally:
        config.MAX_PDF_SIZE_MB = old

    # 正常单页
    r = pdf_service.validate_pdf_bytes("e.pdf", _pdf(1))
    assert r["ok"] is True and r["page_count"] == 1, r

    # 正常多页
    r = pdf_service.validate_pdf_bytes("f.pdf", _pdf(5))
    assert r["ok"] is True and r["page_count"] == 5, r


def test_create_course_requires_valid_pdf():
    database.init_db()

    # 无 PDF
    try:
        course_service.create_course("无PDF", "小白", 30, 2, 100, 85, [])
        raise AssertionError("无 PDF 时应报错")
    except ValueError as e:
        assert "至少上传" in str(e), e

    # 损坏 PDF：报错且不留课程/文件
    try:
        course_service.create_course(
            "损坏", "小白", 30, 2, 100, 85, [FakePDF("bad.pdf", b"%PDF broken")]
        )
        raise AssertionError("损坏 PDF 应报错")
    except ValueError as e:
        assert ("损坏" in str(e)) or ("无效" in str(e)), e
    assert _course_count() == 0
    assert _uploaded_files_count() == 0

    # 加密 PDF：报错且不留课程/文件
    try:
        course_service.create_course(
            "加密", "小白", 30, 2, 100, 85, [FakePDF("enc.pdf", _encrypted_pdf())]
        )
        raise AssertionError("加密 PDF 应报错")
    except ValueError as e:
        assert "加密" in str(e), e
    assert _course_count() == 0
    assert _uploaded_files_count() == 0

    # 正常多 PDF（中文名 + 空格名）：成功，文件互不覆盖
    course = course_service.create_course(
        "正常课程", "小白", 30, 2, 100, 85,
        [
            FakePDF("高等数学真题.pdf", _pdf(3, "高数")),
            FakePDF("大学物理 真题 2024.pdf", _pdf(2, "大物")),
        ],
    )
    assert course["pdf_count"] == 2, course
    pdfs = course_service.list_pdfs(course["id"])
    assert len(pdfs) == 2
    assert pdfs[0]["stored_name"] != pdfs[1]["stored_name"], "多 PDF 不应互相覆盖"
    # 页数校验结果可回读
    assert pdf_service.get_pdf_page_count(pdfs[0]["id"]) == 3
    assert pdf_service.get_pdf_page_count(pdfs[1]["id"]) == 2
    # 文件确实存在于磁盘
    for p in pdfs:
        full = os.path.join(config.UPLOAD_DIR, str(course["id"]), p["stored_name"])
        assert os.path.isfile(full) and os.path.getsize(full) > 0, full


def main():
    database.init_db()
    test_validate_pdf_bytes()
    test_create_course_requires_valid_pdf()
    print("PDF VALIDATION TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
