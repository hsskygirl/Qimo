# -*- coding: utf-8 -*-
"""
顶部六模块导航 UI 回归测试（独立临时数据库，不触碰真实数据）。

覆盖：
- 顶部导航六项顺序固定、始终存在；
- 按指定顺序反复切换模块（至少 10 轮），每次只显示当前模块、旧内容完全消失、
  高亮正确、页面结构不随切换次数累积；
- 未选择课程时五个数据模块显示统一空状态，不访问课程、不调用 AI、不报错。
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_page_navigation_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import course_service  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

APP_PATH = os.path.join(config.BASE_DIR, "app.py")

# 六个模块：(页面键, 导航标签, 模块页头) —— 顺序固定，与 ui/navbar.py 一致
MODULES = [
    ("my_courses", "📖 我的课程", "我的课程"),
    ("pdf_parse", "📄 PDF解析", "PDF 解析"),
    ("exam_analysis", "🔍 考情分析", "考情分析"),
    ("review_plan", "🗓️ 复习计划", "复习计划"),
    ("ai_teaching", "🤖 AI教学", "AI教学"),
    ("quick_memory", "⚡ 考前速记", "考前速记"),
]
NAV_LABELS = [label for _, label, _ in MODULES]
LABEL_OF = {key: label for key, label, _ in MODULES}
HEADER_OF = {key: header for key, _, header in MODULES}

# 用户要求的切换顺序（一轮 = 10 次导航）
SEQUENCE = [
    "my_courses", "pdf_parse", "exam_analysis", "pdf_parse", "my_courses",
    "quick_memory", "ai_teaching", "quick_memory", "review_plan", "my_courses",
]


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
    course = course_service.create_course(
        name, "小白", 30, 2.0, 100.0, 85.0, [FakePDF(f"{name}.pdf", data)]
    )
    return course


def _assert_no_exception(at, step):
    assert not at.exception, f"{step} 出现异常：{[e.value for e in at.exception]}"


def _assert_nav_present(at, step):
    assert len(at.pills) == 1, f"{step}：顶部导航应存在且唯一"
    assert at.pills[0].options == NAV_LABELS, (
        f"{step}：顶部导航顺序/文案被改变：{at.pills[0].options}"
    )


def _go(at, key, step):
    at.pills[0].select(LABEL_OF[key]).run()
    _assert_no_exception(at, step)


def _snapshot(at):
    """当前页面结构快照；同一模块多次到达时应完全一致（用于检测残留/叠加）。"""
    return {
        "header": tuple(h.value for h in at.header),
        "subheader": tuple(s.value for s in at.subheader),
        "markdown": tuple(m.value for m in at.markdown),
        "caption": tuple(c.value for c in at.caption),
        "button": tuple((b.label, bool(b.disabled)) for b in at.button),
        "info": tuple(i.value for i in at.info),
        "success": tuple(s.value for s in at.success),
        "warning": tuple(w.value for w in at.warning),
        "error": tuple(e.value for e in at.error),
        "metric": tuple((m.label, m.value) for m in at.metric),
        "dataframe_count": len(at.dataframe),
    }


def _assert_module(at, key, step):
    _assert_no_exception(at, step)
    _assert_nav_present(at, step)
    assert at.session_state["page"] == key, (
        f"{step}：page 应为 {key}，实际 {at.session_state['page']}"
    )
    assert at.pills[0].value == LABEL_OF[key], (
        f"{step}：当前高亮应为「{LABEL_OF[key]}」，实际 {at.pills[0].value!r}"
    )
    assert [h.value for h in at.header] == [HEADER_OF[key]], (
        f"{step}：应只显示「{HEADER_OF[key]}」，实际页头 {[h.value for h in at.header]}"
    )


def test_navigation_switching():
    database.init_db()
    course = _make_course("导航课程A")

    at = AppTest.from_file(APP_PATH, default_timeout=120)
    at.run()
    _assert_no_exception(at, "启动")
    _assert_module(at, "my_courses", "启动")

    # 选择当前课程，让 PDF 解析 / 考情分析展示真实内容（而非空状态）
    select = [b for b in at.button if b.label == "选择此课程"]
    assert select, "应存在「选择此课程」按钮"
    select[0].click().run()
    _assert_no_exception(at, "选择课程")
    assert at.session_state["current_course_id"] == course["id"], "选择课程后应写入全局课程 ID"

    first_snapshot = {}
    for round_no in range(1, 11):
        for key in SEQUENCE:
            step = f"第{round_no}轮 {key}"
            _go(at, key, step)
            _assert_module(at, key, step)
            snap = _snapshot(at)
            if key not in first_snapshot:
                first_snapshot[key] = snap
            else:
                assert snap == first_snapshot[key], (
                    f"{step}：页面内容与首次进入不一致（疑似旧内容残留或叠加）"
                )

    # 全程切换后全局课程不丢失
    assert at.session_state["current_course_id"] == course["id"], "切换模块不应丢失全局当前课程"
    print("NAV SWITCHING (10 ROUNDS) OK")


def test_no_course_empty_states():
    # 新会话：默认未选择任何课程
    at = AppTest.from_file(APP_PATH, default_timeout=120)
    at.run()
    _assert_no_exception(at, "空状态启动")
    assert at.session_state["current_course_id"] is None, "新会话不应有当前课程"

    data_modules = [
        "pdf_parse", "exam_analysis", "review_plan",
        "ai_teaching", "quick_memory",
    ]
    for key in data_modules:
        step = f"空状态 {key}"
        _go(at, key, step)
        _assert_module(at, key, step)
        infos = [i.value for i in at.info]
        assert any("尚未选择课程" in t for t in infos), f"{step}：缺少「先选择课程」空状态提示"
        # 未选择课程：不得出现 AI 调用按钮、统计表格或指标
        assert not any(b.label == "生成 AI 考情解读" for b in at.button), f"{step}：不应出现 AI 解读按钮"
        assert not any(b.label == "开始识别" for b in at.button), f"{step}：不应出现 PDF 识别按钮"
        assert len(at.dataframe) == 0, f"{step}：不应渲染统计表格"
        assert len(at.metric) == 0, f"{step}：不应渲染指标"
    print("NO COURSE EMPTY STATE OK")


def main():
    test_navigation_switching()
    test_no_course_empty_states()
    print("PAGE NAVIGATION UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)

