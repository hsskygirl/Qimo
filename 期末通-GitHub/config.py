# -*- coding: utf-8 -*-
"""
全局配置模块
集中管理项目路径和常量，方便后续扩展（例如接入 AI 能力时新增配置项）。
"""
import os

# 项目根目录（本文件所在目录）
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 数据目录：存放 SQLite 数据库和上传的 PDF 文件。
# 支持通过环境变量 QIMOTONG_DATA_DIR 覆盖（用于测试隔离），未设置时使用项目 data 目录。
DATA_DIR = os.environ.get("QIMOTONG_DATA_DIR") or os.path.join(BASE_DIR, "data")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")

# SQLite 数据库文件路径
DB_PATH = os.path.join(DATA_DIR, "app.db")

# 基础水平可选项
BASE_LEVELS = ["小白", "有点基础", "基础较好"]

# 单个 PDF 上传大小上限（MB）。
# 需与 .streamlit/config.toml 的 [server] maxUploadSize / maxMessageSize 保持一致，
# 避免出现「服务端允许但 WebSocket 消息超限」导致浏览器 Connection Lost。
MAX_PDF_SIZE_MB = 200


def ensure_dirs() -> None:
    """确保数据目录存在（程序启动时调用一次即可）。"""
    os.makedirs(UPLOAD_DIR, exist_ok=True)
