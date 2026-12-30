# -*- coding: utf-8 -*-
"""
API 设置与统一 AI 服务测试。

说明：所有网络请求都用 unittest.mock 模拟，不会调用真实的付费 API。
"""
import os
import shutil
import sys
from unittest.mock import Mock, patch

import pymupdf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_api")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import ai_service, api_settings_service, course_service  # noqa: E402

TEST_KEY = "sk-test-secret-123456"


class FakePDF:
    """模拟上传的 PDF 文件对象。"""

    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_pdf() -> bytes:
    """生成一份有效的单页 PDF 字节（创建课程现在要求真实有效的 PDF）。"""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "api settings", fontsize=16)
    data = doc.tobytes()
    doc.close()
    return data


def _fake_response(status_code=200, payload=None):
    """构造模拟的 requests 响应对象。"""
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = (
        payload
        if payload is not None
        else {"choices": [{"message": {"content": "ok"}}]}
    )
    return resp


def main() -> None:
    database.init_db()

    # 1. 默认配置
    settings = api_settings_service.get_settings()
    assert settings["base_url"] == "https://api.deepseek.com"
    assert settings["api_key"] == ""
    assert settings["model"] == "deepseek-chat"
    assert settings["max_input_tokens"] == 32000
    assert api_settings_service.is_configured(settings) is False

    # 2. 未配置 API 时，调用服务应提示先完成配置
    try:
        ai_service.test_connection()
        raise AssertionError("未配置时不应连接成功")
    except ai_service.AIServiceError as exc:
        assert "配置" in str(exc)

    # 3. 表单校验
    errors = api_settings_service.validate_settings("", "", "", 0)
    assert errors
    assert any("Base URL" in e for e in errors)
    assert any("API Key" in e for e in errors)
    assert any("模型" in e for e in errors)
    assert any("Token" in e for e in errors)
    assert api_settings_service.validate_settings("ftp://x", "k", "m", 100)
    assert api_settings_service.validate_settings("https://x.com", "k", "m", -1)
    assert api_settings_service.validate_settings("https://x.com", "k", "m", 1.5)
    assert api_settings_service.validate_settings("https://x.com", "k", "m", 1000) == []

    # 4. 新增 API 设置表不应影响已有课程数据
    course = course_service.create_course(
        "高等数学", "小白", 30, 2.5, 100, 85, [FakePDF("2023真题.pdf", _make_pdf())]
    )
    database.init_db()  # 再次初始化（模拟重启/升级）
    assert course_service.get_course(course["id"]) is not None
    assert course_service.get_course(course["id"])["pdf_count"] == 1

    # 5. 保存设置并重新读取（持久化）
    saved = api_settings_service.save_settings(
        "https://api.deepseek.com/", TEST_KEY, "deepseek-chat", 32000
    )
    assert saved["base_url"] == "https://api.deepseek.com"
    assert saved["api_key"] == TEST_KEY
    assert saved["model"] == "deepseek-chat"
    assert saved["max_input_tokens"] == 32000
    assert api_settings_service.is_configured() is True
    reloaded = api_settings_service.get_settings()
    assert reloaded["api_key"] == TEST_KEY
    assert reloaded["base_url"] == "https://api.deepseek.com"

    # 6. API Key 留空时沿用已保存的 Key
    saved2 = api_settings_service.save_settings(
        "https://example.com/v1", "", "test-model", 8000
    )
    assert saved2["api_key"] == TEST_KEY
    assert saved2["base_url"] == "https://example.com/v1"
    assert saved2["model"] == "test-model"
    assert saved2["max_input_tokens"] == 8000
    assert course_service.get_course(course["id"]) is not None

    # 7. 测试连接成功：只发送极小请求（max_tokens=1），Key 只在请求头里
    with patch("services.ai_service.requests.post") as mock_post:
        mock_post.return_value = _fake_response(200)
        ai_service.test_connection("https://api.deepseek.com/", "", "deepseek-chat")

    assert mock_post.call_count == 1
    args, kwargs = mock_post.call_args
    assert args[0] == "https://api.deepseek.com/chat/completions"
    assert kwargs["headers"]["Authorization"] == f"Bearer {TEST_KEY}"
    payload = kwargs["json"]
    assert payload["max_tokens"] == 1
    assert payload["model"] == "deepseek-chat"
    assert len(payload["messages"]) == 1
    assert len(payload["messages"][0]["content"]) <= 4
    assert kwargs["timeout"] is not None

    # 8. 兼容 Base URL 的各种写法
    assert (
        ai_service._build_chat_url("https://api.deepseek.com/v1")
        == "https://api.deepseek.com/v1/chat/completions"
    )
    assert (
        ai_service._build_chat_url("https://api.deepseek.com/v1/chat/completions")
        == "https://api.deepseek.com/v1/chat/completions"
    )

    # 9. 各种失败情况：中文提示，且不泄漏 API Key
    for status, expected in [
        (401, "API Key"),
        (403, "API Key"),
        (404, "模型"),
        (429, "频繁"),
        (500, "服务"),
    ]:
        with patch("services.ai_service.requests.post") as mock_post:
            mock_post.return_value = _fake_response(status)
            try:
                ai_service.test_connection("https://api.deepseek.com", TEST_KEY, "deepseek-chat")
                raise AssertionError("应抛出异常")
            except ai_service.AIServiceError as exc:
                msg = str(exc)
                assert expected in msg, msg
                assert TEST_KEY not in msg
                assert "Bearer" not in msg

    # 超时
    with patch("services.ai_service.requests.post") as mock_post:
        mock_post.side_effect = ai_service.requests.exceptions.Timeout("secret?")
        try:
            ai_service.test_connection("https://api.deepseek.com", TEST_KEY, "deepseek-chat")
            raise AssertionError("应抛出异常")
        except ai_service.AIServiceError as exc:
            assert "超时" in str(exc)
            assert TEST_KEY not in str(exc)
            assert exc.__cause__ is None

    # 连接超时与读取超时需分别给出不同提示
    with patch("services.ai_service.requests.post") as mock_post:
        mock_post.side_effect = ai_service.requests.exceptions.ConnectTimeout()
        try:
            ai_service.test_connection("https://api.deepseek.com", TEST_KEY, "deepseek-chat")
            raise AssertionError("应抛出异常")
        except ai_service.AIServiceError as exc:
            assert "连接 API 服务超时" in str(exc)
            assert "请检查网络或 API 地址" in str(exc)
            assert TEST_KEY not in str(exc)

    with patch("services.ai_service.requests.post") as mock_post:
        mock_post.side_effect = ai_service.requests.exceptions.ReadTimeout()
        try:
            ai_service.test_connection("https://api.deepseek.com", TEST_KEY, "deepseek-chat")
            raise AssertionError("应抛出异常")
        except ai_service.AIServiceError as exc:
            assert "AI 响应超时" in str(exc)
            assert "稍后重试" in str(exc)
            assert TEST_KEY not in str(exc)

    # 无法连接
    with patch("services.ai_service.requests.post") as mock_post:
        mock_post.side_effect = ai_service.requests.exceptions.ConnectionError("secret?")
        try:
            ai_service.test_connection("https://api.deepseek.com", TEST_KEY, "deepseek-chat")
            raise AssertionError("应抛出异常")
        except ai_service.AIServiceError as exc:
            assert "无法连接" in str(exc)
            assert TEST_KEY not in str(exc)

    # 10. 统一聊天入口读取已保存的配置
    with patch("services.ai_service.requests.post") as mock_post:
        mock_post.return_value = _fake_response(
            200, {"choices": [{"message": {"content": "你好"}}]}
        )
        content = ai_service.chat_completion(
            [{"role": "user", "content": "你好"}], max_tokens=100
        )
        assert content == "你好"
    args, kwargs = mock_post.call_args
    assert args[0] == "https://example.com/v1/chat/completions"
    assert kwargs["json"]["model"] == "test-model"
    assert kwargs["json"]["max_tokens"] == 100
    # 未显式传 timeout 时，保持默认超时不变
    assert kwargs["timeout"] == (10, 60)

    # 11. 返回格式异常时给出中文提示
    with patch("services.ai_service.requests.post") as mock_post:
        mock_post.return_value = _fake_response(200, {"unexpected": True})
        try:
            ai_service.chat_completion([{"role": "user", "content": "hi"}])
            raise AssertionError("应抛出异常")
        except ai_service.AIServiceError as exc:
            assert "格式异常" in str(exc)

    print("API SETTINGS TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
