# gui_image.py
# 职责：截图差异计算工具。
# Agent 端用它判断画面是否变化（中间动作事件是否配图、结束图是否已更新）。
# 注意：本模块只在服务器端（gui_agent.py）使用，不随客户端 EXE 分发。

import base64
import os
from io import BytesIO

from PIL import Image, ImageChops, ImageStat


DEFAULT_CHANGE_THRESHOLD = 0.02
COMPARE_SIZE = (160, 120)


def decode_image_bytes(image_base64):
    """把 data URL 或裸 Base64 截图解码为字节。"""
    if not image_base64:
        return b""
    raw = image_base64.split(",", 1)[1] if image_base64.startswith("data:") else image_base64
    return base64.b64decode(raw)


def screenshot_change_ratio(before_base64, after_base64):
    """计算缩小后的平均像素差异，避免时钟或 Base64 编码差异造成重复发图。"""
    if not before_base64 or not after_base64:
        return 1.0
    if before_base64 == after_base64:
        return 0.0

    def load_image(image_base64):
        with Image.open(BytesIO(decode_image_bytes(image_base64))) as source:
            return source.convert("RGB").resize(COMPARE_SIZE, Image.BILINEAR)

    try:
        before = load_image(before_base64)
        after = load_image(after_base64)
        difference = ImageChops.difference(before, after)
        return sum(ImageStat.Stat(difference).mean) / (3 * 255.0)
    except Exception as exc:
        print(f"截图差异计算失败，按原始内容是否相同处理: {exc}")
        return 0.0 if before_base64 == after_base64 else 1.0


def screenshots_have_changed(before_base64, after_base64, threshold=None):
    if threshold is None:
        threshold = float(os.getenv("SCREENSHOT_CHANGE_THRESHOLD", str(DEFAULT_CHANGE_THRESHOLD)))
    return screenshot_change_ratio(before_base64, after_base64) > threshold
