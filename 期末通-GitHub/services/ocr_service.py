# -*- coding: utf-8 -*-
"""
本地 OCR 服务模块
使用 RapidOCR（onnxruntime）在本地识别页面图片中的文字。
本模块只做“识别”，不补全、不猜测识别不出的内容。
"""
import time
from importlib.metadata import PackageNotFoundError, version

_ENGINE = None


class OCRError(Exception):
    """OCR 识别失败。"""


def engine_version() -> str:
    """返回 OCR 引擎名称及版本，保存到数据库便于追溯。"""
    try:
        return f"rapidocr_onnxruntime {version('rapidocr_onnxruntime')}"
    except PackageNotFoundError:
        return "rapidocr_onnxruntime"


def _get_engine():
    """延迟加载 OCR 引擎（整个进程只初始化一次）。"""
    global _ENGINE
    if _ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except Exception:
            raise OCRError(
                "OCR 引擎未安装或加载失败，请先在虚拟环境中安装 rapidocr_onnxruntime。"
            ) from None
        try:
            _ENGINE = RapidOCR()
        except Exception:
            raise OCRError("OCR 引擎初始化失败，请检查依赖是否安装完整。") from None
    return _ENGINE


def _box_to_list(box):
    """把文字框坐标转成可 JSON 序列化的 [[x, y], ...]。"""
    try:
        return [[float(point[0]), float(point[1])] for point in box]
    except (TypeError, ValueError, IndexError):
        return []


def ocr_image(image_path: str) -> dict:
    """识别一张图片，返回识别结果（不修改原图，不补全文字）。

    返回：
        {
          "lines": [{"text": str, "confidence": float, "box": [[x, y], ...]}, ...],
          "average_confidence": float,
          "elapsed": float,
        }
    """
    engine = _get_engine()
    started = time.time()
    try:
        result, _elapse = engine(str(image_path))
    except Exception:
        raise OCRError("图片识别失败，请检查图片是否可读后重试。") from None
    elapsed = time.time() - started

    lines = []
    if result:
        for item in result:
            try:
                box, text, score = item[0], item[1], item[2]
            except (IndexError, TypeError):
                continue
            text = str(text).strip()
            if not text:
                continue
            try:
                confidence = float(score)
            except (TypeError, ValueError):
                confidence = 0.0
            lines.append(
                {
                    "text": text,
                    "confidence": confidence,
                    "box": _box_to_list(box),
                }
            )

    average = sum(l["confidence"] for l in lines) / len(lines) if lines else 0.0
    return {
        "lines": lines,
        "average_confidence": average,
        "elapsed": elapsed,
    }
