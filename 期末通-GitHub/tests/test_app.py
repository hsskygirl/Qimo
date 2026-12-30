# -*- coding: utf-8 -*-
"""
Streamlit 界面集成测试：
1. 我的课程与创建页能正常渲染；
2. 完整创建课程流程（填写表单 -> 上传 PDF -> 提交 -> 保存数据 -> 自动设为当前课程）；
3. API 设置入口与保存流程；
4. PDF 解析流程（选择当前课程 -> 顶部导航进入 PDF 解析 -> OCR -> 拆分题目）。
"""
import os
import shutil
import sys
from datetime import date, timedelta
from unittest.mock import Mock, patch

import pymupdf  # noqa: E402

# 把项目根目录加入 sys.path，确保 app.py 内的 import 能正常解析
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

# 在 AppTest 运行 app.py 之前导入 config，并切换到独立的测试数据目录，
# 这样测试不会读写真实数据（data/app.db 与 data/uploads）。
import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_app")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

from streamlit.testing.v1 import AppTest  # noqa: E402

APP_PATH = os.path.join(config.BASE_DIR, "app.py")


def _new_app() -> AppTest:
    return AppTest.from_file(APP_PATH, default_timeout=60)


def _find(widgets, label):
    """按 label 查找控件，避免依赖控件在页面中的渲染顺序（列布局会打乱顺序）。"""
    for w in widgets:
        if getattr(w, "label", None) == label:
            return w
    raise AssertionError(f"未找到控件：{label}")


def _find_button(at, label):
    for b in at.button:
        if b.label == label:
            return b
    raise AssertionError(f"未找到按钮：{label}")


def _fake_chat_response(status_code=200):
    """构造模拟的 OpenAI 兼容接口响应。"""
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
    return resp


def _make_pdf_bytes(label: str) -> bytes:
    """生成一页可被本地 OCR 识别的测试 PDF。"""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), f"Final Exam 2024 {label}", fontsize=28)
    page.insert_text((72, 170), "1. What is 2 + 2?", fontsize=18)
    page.insert_text((72, 240), "A. 4", fontsize=18)
    page.insert_text((72, 310), "B. 5", fontsize=18)
    data = doc.tobytes()
    doc.close()
    return data


def _collect_page_text(at) -> str:
    """收集页面上的普通文本内容，用于检查是否出现敏感信息。"""
    parts = []
    for collection in (
        at.markdown,
        at.caption,
        at.info,
        at.success,
        at.warning,
        at.error,
        at.text,
    ):
        for el in collection:
            value = getattr(el, "value", None)
            if isinstance(value, str):
                parts.append(value)
    return "\n".join(parts)


def test_home_and_create_render() -> None:
    """我的课程与创建页能正常渲染且无异常。"""
    at = _new_app()
    at.run()
    assert not at.exception, f"首页渲染异常：{at.exception}"
    assert at.header and at.header[0].value == "我的课程"

    # 顶部导航固定六项
    assert at.pills and at.pills[0].options == [
        "📖 我的课程", "📄 PDF解析", "🔍 考情分析", "🗓️ 复习计划",
        "🤖 AI教学", "⚡ 考前速记",
    ]

    # 通过「创建课程」按钮进入创建表单
    _find_button(at, "➕ 创建课程").click().run()
    assert not at.exception, f"创建页渲染异常：{at.exception}"
    assert any(ti.label == "课程名称 *" for ti in at.text_input), "应包含课程名称输入框"


def test_full_create_flow() -> None:
    """完整创建课程流程：提交表单 -> 保存数据 -> 自动设为当前课程，且不重复创建。"""
    at = _new_app()
    at.run()
    assert not at.exception, f"首页渲染异常：{at.exception}"

    # 1. 进入创建课程表单
    _find_button(at, "➕ 创建课程").click().run()
    assert not at.exception, f"进入创建页异常：{at.exception}"

    # 2. 填写表单（按 label 定位控件，含上传两个 PDF）
    _find(at.text_input, "课程名称 *").set_value("高等数学")
    _find(at.radio, "基础水平 *").set_value("小白")
    _find(at.date_input, "考试日期 *").set_value(date.today() + timedelta(days=30))
    _find(at.number_input, "每日可投入学习时长（小时）*").set_value(2.5)
    _find(at.number_input, "试卷总分 *").set_value(100.0)
    _find(at.number_input, "目标分数 *").set_value(85.0)
    _find(at.file_uploader, "上传历年真题（PDF，可多选）*").set_value(
        [
            ("2023真题.pdf", _make_pdf_bytes("A"), "application/pdf"),
            ("2024真题.pdf", _make_pdf_bytes("B"), "application/pdf"),
        ]
    )

    # 3. 提交表单
    at.form_submit_button[0].click().run()
    assert not at.exception, f"提交表单后异常：{at.exception}"

    # 4. 数据已保存：恰好 1 门课程（未重复创建），且两个 PDF 已记录
    from services import course_service  # noqa: E402

    courses = course_service.list_courses()
    assert len(courses) == 1, f"应创建 1 门课程（未重复），实际 {len(courses)}"
    assert courses[0]["name"] == "高等数学"
    assert courses[0]["pdf_count"] == 2, f"应保存 2 个 PDF，实际 {courses[0]['pdf_count']}"

    # 5. 已回到我的课程，并自动设为当前课程
    assert at.header and at.header[0].value == "我的课程", "创建成功后应回到我的课程"
    assert any("高等数学" in m.value for m in at.markdown), "我的课程应展示新创建的课程卡片"
    assert at.session_state["current_course_id"] == courses[0]["id"], "创建成功后应自动设为当前课程"


def test_api_settings_flow() -> None:
    """API 设置：入口、未配置提示、保存设置、不回显 Key、模拟重启后读取。"""
    at = _new_app()
    at.run()
    assert not at.exception, f"首页渲染异常：{at.exception}"

    # 1. 通过「我的课程」工具栏进入 API 设置
    _find_button(at, "⚙️ API 设置").click().run()
    assert not at.exception, f"API 设置页渲染异常：{at.exception}"
    assert at.header and at.header[0].value == "API 设置", "应进入 API 设置页面"

    # 2. 未配置时给出提示
    assert any("尚未完成 API 配置" in i.value for i in at.info), "未配置时应提示先完成配置"

    # 3. 填写并保存设置
    from services import api_settings_service  # noqa: E402

    _find(at.text_input, "API Base URL").set_value("https://api.example.com/v1")
    _find(at.text_input, "API Key").set_value("sk-secret-ui-test-999")
    _find(at.text_input, "模型名称").set_value("test-model")
    _find(at.number_input, "最大输入 Token 数").set_value(8000)

    # 3.1 测试连接按钮：使用模拟响应，不调用真实 API；测试后不自动保存
    from services import ai_service  # noqa: E402

    with patch.object(ai_service.requests, "post", return_value=_fake_chat_response()) as mock_post:
        _find(at.form_submit_button, "测试连接").click().run()
    assert not at.exception, f"测试连接时异常：{at.exception}"
    assert mock_post.called, "测试连接应发起一次模拟请求"
    assert any("连接成功" in s.value for s in at.success), "应显示连接成功提示"
    assert api_settings_service.get_settings()["api_key"] == "", "测试连接不应保存设置"

    # 3.2 保存设置
    _find(at.form_submit_button, "保存设置").click().run()
    assert not at.exception, f"保存 API 设置时异常：{at.exception}"

    # 4. 设置已写入本地数据库
    saved = api_settings_service.get_settings()
    assert saved["base_url"] == "https://api.example.com/v1"
    assert saved["api_key"] == "sk-secret-ui-test-999"
    assert saved["model"] == "test-model"
    assert saved["max_input_tokens"] == 8000

    # 5. 页面给出成功提示，且页面文本中没有明文 API Key
    page_text = _collect_page_text(at)
    assert "API 设置已保存" in page_text
    assert "sk-secret-ui-test-999" not in page_text

    # 6. 模拟重启：新建 AppTest 会话重新进入 API 设置页
    at2 = _new_app()
    at2.run()
    assert not at2.exception
    _find_button(at2, "⚙️ API 设置").click().run()
    assert not at2.exception

    # 已保存的配置应从数据库读回
    assert _find(at2.text_input, "API Base URL").value == "https://api.example.com/v1"
    assert _find(at2.text_input, "模型名称").value == "test-model"
    assert _find(at2.number_input, "最大输入 Token 数").value == 8000
    # API Key 不回显
    assert _find(at2.text_input, "API Key").value == ""
    assert any("API 配置已保存" in s.value for s in at2.success)
    assert "sk-secret-ui-test-999" not in _collect_page_text(at2)

    # 7. 原有课程数据仍然保留
    from services import course_service  # noqa: E402

    assert len(course_service.list_courses()) == 1, "保存 API 设置不应影响已有课程"


def test_pdf_parse_flow() -> None:
    """PDF 解析：选择当前课程 -> 顶部导航进入 -> 选择 PDF -> 开始识别 -> 查看 OCR 文字。"""
    at = _new_app()
    at.run()
    assert not at.exception, f"首页渲染异常：{at.exception}"

    # 1. 选择当前课程（上一测试已创建「高等数学」）
    _find_button(at, "选择此课程").click().run()
    assert not at.exception, f"选择课程异常：{at.exception}"

    # 2. 通过顶部导航进入 PDF 解析页
    at.pills[0].select("📄 PDF解析").run()
    assert not at.exception, f"PDF 解析页渲染异常：{at.exception}"
    assert at.header and at.header[0].value == "PDF 解析"
    assert at.selectbox, "应能选择已上传的 PDF"

    # 3. 手动点击开始识别（真实本地 OCR，合成 PDF 只有 1 页）
    _find_button(at, "开始识别").click().run(timeout=180)
    assert not at.exception, f"PDF 识别时异常：{at.exception}"
    assert any("识别完成" in s.value for s in at.success), "应显示识别完成提示"

    # 4. 逐页查看：应显示 OCR 文字
    page_text = "\n".join(t.value for t in at.text)
    assert any(
        k in page_text for k in ("Final", "Exam", "2024", "Question")
    ), "应显示识别出的 OCR 文字"

    # 5. 识别失败 / 待复核区域应存在，且当前没有失败页
    assert any("没有识别失败" in s.value for s in at.success)

    # 6. 题目拆分：点击「开始拆分题目」，应能拆分出题目
    from services import course_service, question_service  # noqa: E402

    course = course_service.list_courses()[0]
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    _find_button(at, "开始拆分题目").click().run(timeout=180)
    assert not at.exception, f"题目拆分时异常：{at.exception}"
    assert any("拆分完成" in s.value for s in at.success), "应显示拆分完成提示"
    assert len(question_service.list_questions(pdf_id)) >= 1, "应拆分出至少一道题"


def main() -> None:
    test_home_and_create_render()
    test_full_create_flow()
    test_api_settings_flow()
    test_pdf_parse_flow()
    print("APP TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
