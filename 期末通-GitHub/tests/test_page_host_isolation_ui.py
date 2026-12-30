# -*- coding: utf-8 -*-
"""页面根宿主隔离回归测试（独立临时数据库，不触碰真实数据）。

所有模块内容必须渲染在唯一、非 keyed、固定位置的页面宿主容器内；顶部导航
渲染在宿主之外。本测试锁定这一结构，并覆盖六个模块反复切换后宿主仍唯一。
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_page_host_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import course_service  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

APP_PATH = os.path.join(config.BASE_DIR, "app.py")

NAV_LABELS = [
    "📖 我的课程", "📄 PDF解析", "🔍 考情分析", "🗓️ 复习计划",
    "🤖 AI教学", "⚡ 考前速记",
]
HEADERS = ["我的课程", "PDF 解析", "考情分析", "复习计划", "AI教学", "考前速记"]


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_course(name):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), f"Final Exam {name}", fontsize=18)
    data = doc.tobytes()
    doc.close()
    return course_service.create_course(
        name, "小白", 30, 2.0, 100.0, 85.0, [FakePDF(f"{name}.pdf", data)]
    )


def _assert_single_page_host(at, expected_header, step):
    """所有模块输出必须在唯一、非 keyed、固定位置页面宿主内。"""
    assert not at.exception, f"{step} 出现异常：{[e.value for e in at.exception]}"
    assert at.container, f"{step}：未找到页面宿主容器"
    host = at.container[0]
    assert host.proto.WhichOneof("type") == "flex_container", f"{step}：页面宿主类型异常"
    assert host.proto.height_config.pixel_height == 0, f"{step}：页面宿主不应该是固定高度卡片"
    assert getattr(host, "key", None) is None, f"{step}：页面宿主不应使用稳定 key"
    assert [h.value for h in at.header] == [expected_header], f"{step}：当前模块标题不正确"
    assert [h.value for h in host.header] == [expected_header], (
        f"{step}：模块标题不在统一的页面宿主内，疑似又写回了根容器"
    )
    assert [s.value for s in host.subheader] == [s.value for s in at.subheader], (
        f"{step}：页面存在宿主外的子标题，疑似模块内容越出宿主"
    )


def main():
    database.init_db()
    course = _make_course("页面宿主课程")

    at = AppTest.from_file(APP_PATH, default_timeout=120)
    at.run()
    _assert_single_page_host(at, "我的课程", "启动首页")

    # 选择课程，让后续数据模块有真实内容
    select = [b for b in at.button if b.label == "选择此课程"]
    assert select, "应存在「选择此课程」按钮"
    select[0].click().run()
    _assert_single_page_host(at, "我的课程", "选择课程后")

    # 按导航顺序往返切换两轮，每次都检查宿主唯一且不换 key
    for _round in range(2):
        for label, header in zip(NAV_LABELS, HEADERS):
            step = f"第{_round + 1}轮 {header}"
            at.pills[0].select(label).run()
            _assert_single_page_host(at, header, step)

    print("PAGE HOST ISOLATION UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)

