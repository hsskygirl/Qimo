# -*- coding: utf-8 -*-
"""
API 设置业务模块
负责 API 配置的默认值、校验、保存与读取（保存在本地 SQLite，重启后仍然有效）。
"""
from urllib.parse import urlparse

from database import get_connection

# 默认配置
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_MAX_INPUT_TOKENS = 32000


def _default_settings() -> dict:
    """未保存过设置时返回的默认值。"""
    return {
        "base_url": DEFAULT_BASE_URL,
        "api_key": "",
        "model": DEFAULT_MODEL,
        "max_input_tokens": DEFAULT_MAX_INPUT_TOKENS,
        "updated_at": None,
    }


def get_settings() -> dict:
    """读取本地 API 设置；未保存过时返回默认值。"""
    settings = _default_settings()
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM api_settings WHERE id = 1").fetchone()
    finally:
        conn.close()

    if row is not None:
        data = dict(row)
        settings.update(
            {
                "base_url": data.get("base_url") or DEFAULT_BASE_URL,
                "api_key": data.get("api_key") or "",
                "model": data.get("model") or DEFAULT_MODEL,
                "max_input_tokens": data.get("max_input_tokens") or DEFAULT_MAX_INPUT_TOKENS,
                "updated_at": data.get("updated_at"),
            }
        )
    return settings


def normalize_base_url(base_url: str) -> str:
    """去掉首尾空白和末尾斜杠，统一保存格式。"""
    return (base_url or "").strip().rstrip("/")


def validate_settings(
    base_url,
    api_key,
    model,
    max_input_tokens,
    *,
    has_saved_key: bool = False,
) -> list:
    """校验 API 设置，返回中文错误信息列表（空列表表示通过）。"""
    errors = []

    # Base URL：必填，且为有效的 http/https 地址
    base_url = (base_url or "").strip()
    if not base_url:
        errors.append("请填写 API Base URL。")
    else:
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            errors.append("API Base URL 需为有效的 http:// 或 https:// 地址。")

    # API Key：未填写且本地也没有已保存的 Key 时报错
    if not (api_key or "").strip() and not has_saved_key:
        errors.append("请填写 API Key。")

    # 模型名称：必填，由用户自行填写
    if not (model or "").strip():
        errors.append("请填写模型名称。")

    # 最大输入 Token 数：必须是大于 0 的正整数
    try:
        if isinstance(max_input_tokens, bool) or max_input_tokens is None:
            raise ValueError
        tokens = int(max_input_tokens)
        if isinstance(max_input_tokens, str):
            if str(tokens) != max_input_tokens.strip():
                raise ValueError
        elif tokens != max_input_tokens:
            raise ValueError
        if tokens <= 0:
            raise ValueError
    except (TypeError, ValueError):
        errors.append("最大输入 Token 数必须是大于 0 的整数。")

    return errors


def save_settings(base_url, api_key, model, max_input_tokens) -> dict:
    """保存设置。

    说明：API Key 留空时表示沿用本地已保存的 Key（避免每次修改都要重新输入）。
    """
    existing = get_settings()
    new_key = (api_key or "").strip()
    effective_key = new_key or existing.get("api_key", "")

    errors = validate_settings(
        base_url,
        effective_key,
        model,
        max_input_tokens,
        has_saved_key=bool(existing.get("api_key")),
    )
    if errors:
        raise ValueError(errors[0])

    base_url_clean = normalize_base_url(base_url)
    model_clean = (model or "").strip()
    tokens = int(max_input_tokens)

    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO api_settings (id, base_url, api_key, model, max_input_tokens, updated_at)
            VALUES (1, ?, ?, ?, ?, datetime('now', 'localtime'))
            ON CONFLICT(id) DO UPDATE SET
                base_url = excluded.base_url,
                api_key = excluded.api_key,
                model = excluded.model,
                max_input_tokens = excluded.max_input_tokens,
                updated_at = excluded.updated_at
            """,
            (base_url_clean, effective_key, model_clean, tokens),
        )
        conn.commit()
    finally:
        conn.close()

    return get_settings()


def is_configured(settings: dict | None = None) -> bool:
    """判断 API 是否已经完成配置（用于提示用户先配置）。"""
    s = settings if settings is not None else get_settings()
    try:
        tokens = int(s.get("max_input_tokens") or 0)
    except (TypeError, ValueError):
        tokens = 0
    return bool(
        (s.get("base_url") or "").strip()
        and (s.get("api_key") or "").strip()
        and (s.get("model") or "").strip()
        and tokens > 0
    )
