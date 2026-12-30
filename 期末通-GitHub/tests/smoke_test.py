# -*- coding: utf-8 -*-
"""
核心逻辑冒烟测试：数据库 + 课程服务 + 表单校验。
不依赖 Streamlit，可用基础 Python 直接运行。
"""
import os
import shutil
import sys

import pymupdf

# 把项目根目录加入 sys.path，确保能导入 config 等模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import database
from services import course_service
from utils.validators import validate_course_form

# 使用独立的测试数据目录，避免污染真实数据
TEST_DIR = os.path.join(config.BASE_DIR, ".test_data")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

database.init_db()


class FakePDF:
    """模拟 Streamlit 上传文件的简化对象。"""

    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_pdf() -> bytes:
    """生成一份有效的单页 PDF 字节（创建课程现在要求真实有效的 PDF）。"""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "smoke test", fontsize=16)
    data = doc.tobytes()
    doc.close()
    return data


def main() -> None:
    # 1. 初始应为空
    assert course_service.list_courses() == [], "初始应无课程"

    # 2. 表单校验
    pdf = [FakePDF("2023真题.pdf", b"%PDF-1.4 fake")]
    assert validate_course_form("", [], "小白", 30, 2, 100, 85), "空名称应报错"
    assert validate_course_form("高数", [], "小白", 30, 2, 100, 85), "缺少 PDF 应报错"
    assert validate_course_form("高数", pdf, "小白", 0, 2, 100, 85), "天数<=0 应报错"
    err = validate_course_form("高数", pdf, "小白", 30, 2, 100, 150)
    assert err and "不能超过" in err[-1], "目标分超过总分应报错"
    assert validate_course_form("高数", pdf, "小白", 30, 2.5, 100, 85) == [], "合法输入应通过"

    # 3. 创建课程（多个 PDF）
    pdfs = [FakePDF("2023真题.pdf", _make_pdf()), FakePDF("2024 真题.pdf", _make_pdf())]
    course = course_service.create_course("高等数学", "小白", 30, 2.5, 100, 85, pdfs)
    assert course["name"] == "高等数学"
    assert course["days_until_exam"] == 30
    assert course["pdf_count"] == 2

    # 4. PDF 文件确实已保存到本地
    upload_dir = os.path.join(config.UPLOAD_DIR, str(course["id"]))
    files = os.listdir(upload_dir)
    assert len(files) == 2, f"应保存 2 个 PDF，实际 {len(files)}"
    assert all(f.endswith(".pdf") for f in files)

    # 5. 查询
    assert len(course_service.list_courses()) == 1
    assert course_service.get_course(course["id"])["pdf_count"] == 2
    assert len(course_service.list_pdfs(course["id"])) == 2

    # 6. 删除课程：数据库与本地文件都应被清理
    course_service.delete_course(course["id"])
    assert course_service.get_course(course["id"]) is None
    assert course_service.list_courses() == []
    assert not os.path.exists(upload_dir), "删除后上传目录应被清理"

    print("SMOKE TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
