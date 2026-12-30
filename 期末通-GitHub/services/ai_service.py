# -*- coding: utf-8 -*-
"""
统一 AI 服务模块
后续所有 AI 功能都通过本模块调用模型（兼容 OpenAI 的 /chat/completions 接口）。

安全约定：
- API Key 只用于请求头，不写入日志、不拼进报错信息、不在页面明文显示；
- 测试连接只发送极小的请求（max_tokens=1）。
"""
from urllib.parse import urlparse
import math

import requests

from services import api_settings_service


class AIServiceError(Exception):
    """AI 服务调用失败时抛出的异常，消息为通俗中文，不包含敏感信息。"""


_DEFAULT_TIMEOUT = (10, 60)

# 输入预算的保守估算参数（用于执行 API 设置中的 max_input_tokens）
_MESSAGE_OVERHEAD_TOKENS = 8
IMAGE_TOKEN_ESTIMATE = 1024


def estimate_text_tokens(text) -> int:
    """保守估算文本输入 Token：中日韩字符按 1 Token/字，其他字符按 3 字符/Token。"""
    value = str(text or "")
    cjk = 0
    other = 0
    for ch in value:
        code = ord(ch)
        if (
            0x4E00 <= code <= 0x9FFF
            or 0x3400 <= code <= 0x4DBF
            or 0x3000 <= code <= 0x303F
            or 0xFF00 <= code <= 0xFFEF
        ):
            cjk += 1
        else:
            other += 1
    return cjk + math.ceil(other / 3)


def estimate_input_tokens(messages) -> int:
    """估算 OpenAI 格式消息列表的输入 Token（文本 + 固定的图片预留）。"""
    total = 0
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        total += _MESSAGE_OVERHEAD_TOKENS
        content = msg.get("content")
        if isinstance(content, str):
            total += estimate_text_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, str):
                    total += estimate_text_tokens(part)
                elif isinstance(part, dict):
                    ptype = part.get("type")
                    if ptype == "text":
                        total += estimate_text_tokens(part.get("text") or "")
                    elif ptype == "image_url":
                        total += IMAGE_TOKEN_ESTIMATE
                    else:
                        total += 4
    return total


def _build_chat_url(base_url: str) -> str:
    """根据 Base URL 拼出聊天补全接口地址（兼容 OpenAI 格式）。"""
    url = (base_url or "").strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    return url + "/chat/completions"


def _resolve_config(base_url=None, api_key=None, model=None):
    """解析本次调用使用的配置：显式传入优先，否则读取本地保存的设置。

    API Key 传空字符串时，会沿用本地已保存的 Key。
    """
    saved = api_settings_service.get_settings()
    resolved_base_url = (
        base_url if base_url is not None else saved.get("base_url") or ""
    ).strip().rstrip("/")
    resolved_model = (
        model if model is not None else saved.get("model") or ""
    ).strip()
    resolved_key = (api_key or "").strip() or (saved.get("api_key") or "").strip()
    return resolved_base_url, resolved_key, resolved_model


def _friendly_http_error(status_code: int) -> str:
    """把 HTTP 状态码转换成通俗易懂的中文提示（不包含响应原文，避免泄漏敏感信息）。"""
    if status_code in (401, 403):
        return "API Key 无效或无权限，请检查后重试。"
    if status_code == 404:
        return "接口地址或模型名称不正确，请检查 API Base URL 与模型名称。"
    if status_code == 429:
        return "请求过于频繁或额度不足，请稍后再试。"
    if status_code >= 500:
        return "服务暂时不可用，请稍后重试。"
    return f"连接失败（服务器返回状态码 {status_code}），请检查 API 配置。"


def _post_chat(base_url, api_key, model, messages, *, max_tokens, temperature=None, timeout=_DEFAULT_TIMEOUT):
    """向兼容 OpenAI 的接口发送一次聊天补全请求。"""
    url = _build_chat_url(base_url)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if temperature is not None:
        payload["temperature"] = temperature

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
    except requests.exceptions.ConnectTimeout:
        raise AIServiceError("连接 API 服务超时，请检查网络或 API 地址。") from None
    except requests.exceptions.ReadTimeout:
        raise AIServiceError("AI 响应超时，模型可能仍在生成，请稍后重试。") from None
    except requests.exceptions.Timeout:
        raise AIServiceError("连接超时，请检查网络或 API Base URL 是否正确。") from None
    except requests.exceptions.SSLError:
        raise AIServiceError("安全连接失败，请检查 API Base URL 是否为正确的 https 地址。") from None
    except requests.exceptions.ConnectionError:
        raise AIServiceError("无法连接到服务器，请检查网络和 API Base URL 是否正确。") from None
    except requests.exceptions.RequestException:
        raise AIServiceError("连接失败，请检查 API 配置后重试。") from None

    if response.status_code >= 400:
        raise AIServiceError(_friendly_http_error(response.status_code))

    try:
        return response.json()
    except ValueError:
        raise AIServiceError("服务器返回的内容无法解析，请检查 API Base URL 是否为兼容 OpenAI 的接口。") from None


def _ensure_base_url_valid(base_url: str) -> None:
    """校验 Base URL 格式，避免明显写错的地址发起请求。"""
    parsed = urlparse(base_url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AIServiceError("API Base URL 格式不正确，请填写以 http:// 或 https:// 开头的地址。")


def chat_completion(messages, *, max_tokens=1024, temperature=0.7, timeout=_DEFAULT_TIMEOUT):
    """统一的聊天补全调用入口，后续所有 AI 功能都应调用本函数。

    参数：
        messages: OpenAI 格式的消息列表，例如 [{"role": "user", "content": "你好"}]
    返回：
        模型回复的文本内容

    会按 API 设置中的 max_input_tokens 对输入做保守估算校验，
    超过预算时在发起网络请求前抛出 AIServiceError。
    """
    base_url, api_key, model = _resolve_config()
    if not base_url or not api_key or not model:
        raise AIServiceError(
            "尚未配置 API，请先到左侧「API 设置」填写并保存 Base URL、API Key 和模型名称。"
        )
    _ensure_base_url_valid(base_url)

    try:
        input_limit = int(api_settings_service.get_settings().get("max_input_tokens") or 0)
    except (TypeError, ValueError):
        input_limit = 0
    if input_limit > 0:
        estimated = estimate_input_tokens(messages)
        if estimated > input_limit:
            raise AIServiceError(
                f"本次请求预计输入约 {estimated} tokens，超过已设置的最大输入 Token 数"
                f"（{input_limit}）。请精简题目内容，或在「API 设置」中调大上限。"
            )

    data = _post_chat(
        base_url,
        api_key,
        model,
        messages,
        max_tokens=max_tokens,
        temperature=temperature,
        timeout=timeout,
    )
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AIServiceError("模型返回格式异常，请检查接口是否兼容 OpenAI 格式。") from None


def test_connection(base_url=None, api_key=None, model=None, *, timeout=20):
    """测试连接：只发送极小请求（1 个输出 Token），成功返回 None，失败抛出 AIServiceError。"""
    base_url, api_key, model = _resolve_config(base_url, api_key, model)
    if not base_url or not api_key or not model:
        raise AIServiceError("请先完成 API 配置（Base URL、API Key 和模型名称）后再测试连接。")
    _ensure_base_url_valid(base_url)

    # 用最短的提示词 + max_tokens=1，尽可能减少 Token 消耗
    messages = [{"role": "user", "content": "hi"}]
    _post_chat(
        base_url,
        api_key,
        model,
        messages,
        max_tokens=1,
        temperature=0,
        timeout=timeout,
    )
