# -*- coding: utf-8 -*-
"""
考前速记页面 UI 测试（独立临时数据库 + AppTest）。

覆盖：未选课程空状态、进入指定课程、无速记时的生成引导、生成示例速记后展示
章节/知识点/公式/易错点/自测、记忆卡片翻面、标记掌握并持久化、刷新后保留、
切换课程隔离。
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_quick_memory_ui")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    course_service,
    quick_memory_ai as qma,
    quick_memory_service as qms,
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
        name, "小白", 30, 2.0, 100.0, 85.0, [FakePDF(f"{name}.pdf", data)]
    )
    return course


def _find_button(at, label):
    for b in at.button:
        if b.label == label:
            return b
    raise AssertionError(f"未找到按钮：{label}")


def _expander_labels(at):
    return [e.label for e in at.expander]


def main():
    database.init_db()
    course = _make_course("速记UI课程")

    at = AppTest.from_file(APP_PATH, default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]

    # 1. 未选课程空状态
    at.session_state["page"] = "quick_memory"
    at.session_state["current_course_id"] = None
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("尚未选择课程" in i.value for i in at.info)

    # 2. 进入指定课程：无速记时显示生成引导
    at.session_state["current_course_id"] = course["id"]
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert [h.value for h in at.header] == ["考前速记"]
    assert any("考前 30 分钟冲刺" in s.value for s in at.subheader)
    assert any("本课程还没有生成考前速记" in i.value for i in at.info)
    assert any(b.label == "📊 生成系统速记" for b in at.button)
    assert any(b.label == "🧪 生成示例速记" for b in at.button)

    # 3. 生成示例速记 → 展示章节/知识点/公式/易错点/自测
    _find_button(at, "🧪 生成示例速记").click().run()
    assert not at.exception, [e.value for e in at.exception]
    labels = _expander_labels(at)
    # 概念
    assert any("条件概率" == l for l in labels)
    # 公式
    assert any("条件概率公式" == l for l in labels)
    # 易错点
    assert any("混淆 P(A|B) 与 P(AB)" == l for l in labels)
    # 自测（阶段四 tab 内容也在元素树中）
    md = "\n".join(m.value or "" for m in at.markdown)
    assert "示例内容" in md or any("示例内容" in w.value for w in at.warning)
    # 卡片正面
    assert any("什么是条件概率？" in (m.value or "") for m in at.markdown)

    # 4. 记忆卡片翻面
    assert at.session_state.get("qm_card_flipped") in (None, False)
    _find_button(at, "🔄 显示答案").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["qm_card_flipped"] is True

    # 5. 标记掌握并持久化
    master_btn = next((b for b in at.button if b.label == "✓ 已掌握"), None)
    assert master_btn is not None, "应存在「已掌握」按钮"
    master_btn.click().run()
    assert not at.exception, [e.value for e in at.exception]
    pmap = qms.get_progress_map(course["id"])
    assert any(s == qms.STATUS_MASTERED for s in pmap.values())

    # 6. 刷新后学习状态保留
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert qms.get_progress_map(course["id"]) == pmap

    # 7. 切换课程隔离
    course2 = _make_course("隔离UI课程")
    at.session_state["current_course_id"] = course2["id"]
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("本课程还没有生成考前速记" in i.value for i in at.info)
    assert not any("什么是条件概率？" in (m.value or "") for m in at.markdown)

    print("QUICK MEMORY UI TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
