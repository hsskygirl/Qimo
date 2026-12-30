# -*- coding: utf-8 -*-
"""
API 设置页
配置兼容 OpenAI 接口格式的 API，并支持测试连接。
"""
import streamlit as st

from services import ai_service, api_settings_service


def render() -> None:
    """渲染 API 设置页面。"""
    st.header("API 设置")
    st.caption("配置兼容 OpenAI 接口格式的 API。设置保存在本机数据库中，重启程序后仍然有效。")

    saved = api_settings_service.get_settings()
    configured = api_settings_service.is_configured(saved)
    has_saved_key = bool(saved.get("api_key"))

    # 一次性提示（保存成功后显示）
    flash = st.session_state.pop("api_settings_flash", None)
    if flash:
        st.success(flash)

    if configured:
        st.success("API 配置已保存。出于安全考虑，API Key 不会在页面中明文显示。")
    else:
        st.info("尚未完成 API 配置，请先填写并保存 Base URL、API Key 和模型名称。")

    # 每次保存后递增版本号，用新的控件 key 重建表单，
    # 这样可以把密码框里的旧 Key 清空，又不会去改写已实例化控件的 key。
    version = st.session_state.get("api_settings_form_version", 0)

    with st.form("api_settings_form"):
        base_url = st.text_input(
            "API Base URL",
            value=saved.get("base_url") or api_settings_service.DEFAULT_BASE_URL,
            placeholder=api_settings_service.DEFAULT_BASE_URL,
            key=f"api_base_url_{version}",
            help="例如 https://api.deepseek.com；其他兼容 OpenAI 的接口填写对应 Base URL（常见为 https://.../v1）。",
        )
        api_key = st.text_input(
            "API Key",
            type="password",
            value="",
            placeholder="已保存，留空表示不修改" if has_saved_key else "请输入 API Key",
            key=f"api_key_{version}",
            help="出于安全考虑，已保存的 API Key 不会回显；留空表示继续使用已保存的 Key。",
        )
        model = st.text_input(
            "模型名称",
            value=saved.get("model") or api_settings_service.DEFAULT_MODEL,
            placeholder=api_settings_service.DEFAULT_MODEL,
            key=f"api_model_{version}",
            help="可自行填写，例如 deepseek-chat。",
        )
        max_input_tokens = st.number_input(
            "最大输入 Token 数",
            min_value=1,
            max_value=2_000_000,
            value=int(saved.get("max_input_tokens") or api_settings_service.DEFAULT_MAX_INPUT_TOKENS),
            step=1024,
            key=f"api_max_tokens_{version}",
            help="用于后续 AI 功能限制发送给模型的最大输入长度；测试连接不会发送这么多 Token。",
        )

        c1, c2 = st.columns(2)
        test_clicked = c1.form_submit_button("测试连接", use_container_width=True)
        save_clicked = c2.form_submit_button("保存设置", type="primary", use_container_width=True)

    if test_clicked:
        errors = api_settings_service.validate_settings(
            base_url,
            api_key,
            model,
            max_input_tokens,
            has_saved_key=has_saved_key,
        )
        if errors:
            for e in errors:
                st.error(e)
        else:
            with st.spinner("正在测试连接（仅发送极小请求）..."):
                try:
                    ai_service.test_connection(base_url, api_key, model)
                except ai_service.AIServiceError as exc:
                    st.error(str(exc))
                else:
                    st.success("连接成功！API 配置可用。")

    elif save_clicked:
        errors = api_settings_service.validate_settings(
            base_url,
            api_key,
            model,
            max_input_tokens,
            has_saved_key=has_saved_key,
        )
        if errors:
            for e in errors:
                st.error(e)
        else:
            try:
                api_settings_service.save_settings(base_url, api_key, model, max_input_tokens)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["api_settings_flash"] = "API 设置已保存，重启后仍然有效。"
                st.session_state["api_settings_form_version"] = version + 1
                st.rerun()

    st.divider()
    st.caption(
        "说明：设置仅保存在本机 data/app.db 中；API Key 不会显示在页面、日志或报错信息中。"
    )
