# gui_vl.py
import base64
import time
import os
import openai
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

# ---------- 图像压缩配置 ----------
VL_IMAGE_COMPRESSION_ENABLED = os.getenv("VL_IMAGE_COMPRESSION_ENABLED", "true").lower() == "true"
VL_IMAGE_MAX_SIZE = int(os.getenv("VL_IMAGE_MAX_SIZE", "1024"))
VL_IMAGE_QUALITY = int(os.getenv("VL_IMAGE_QUALITY", "85"))
VL_IMAGE_HQ_MAX_SIZE = int(os.getenv("VL_IMAGE_HQ_MAX_SIZE", "2048"))
VL_IMAGE_HQ_QUALITY = int(os.getenv("VL_IMAGE_HQ_QUALITY", "92"))
VL_IMAGE_MAX_KB = int(os.getenv("VL_IMAGE_MAX_KB", "500"))
VLM_TIMEOUT_SECONDS = float(os.getenv("VLM_TIMEOUT_SECONDS", "90"))
VLM_MAX_RETRIES = max(1, int(os.getenv("VLM_MAX_RETRIES", "3")))


class VLMError(RuntimeError):
    """VLM 调用失败；ReAct 主循环收到后应终止任务，而不是开启新一轮。"""


class VLMFatalError(VLMError):
    """配额、认证、参数等确定性错误，重试不会改变结果。"""


class VLMServiceError(VLMError):
    """网络或服务异常已完成有限重试，但仍未获得可用响应。"""


def _is_fatal_vlm_error(exc):
    """识别被负载均衡包装在 502 中的配额耗尽等确定性错误。"""
    error_text = str(exc).lower()
    fatal_markers = (
        "setlimitexceeded",
        "usage limit",
        "service has been paused",
        "insufficient_quota",
        "quota exceeded",
    )
    if any(marker in error_text for marker in fatal_markers):
        return True

    if isinstance(exc, (
        openai.AuthenticationError,
        openai.PermissionDeniedError,
        openai.BadRequestError,
        openai.NotFoundError,
    )):
        return True

    return getattr(exc, "status_code", None) in {400, 401, 403, 404, 422}


def encode_image(image_path, high_quality=False, max_size=None, quality=None):
    """
    将图片编码为 base64，支持分级压缩策略
    
    Args:
        image_path: 图片路径
        high_quality: 是否使用高清模式（使用 VL_IMAGE_HQ_* 配置）
        max_size: 最大边长 (px)，覆盖默认值；设为 -1 或 0 表示不缩放
        quality: JPEG 质量 (1-100)，覆盖默认值
    """
    from io import BytesIO
    from PIL import Image

    # 全局开关：禁用压缩则原图直传
    if not VL_IMAGE_COMPRESSION_ENABLED:
        max_size = -1
        quality = 95
        high_quality = False
        print("[VL] 全局压缩已禁用，使用原图直传")
    else:
        # 确定参数：高清模式 vs 默认模式
        if max_size is None:
            max_size = VL_IMAGE_HQ_MAX_SIZE if high_quality else VL_IMAGE_MAX_SIZE
        if quality is None:
            quality = VL_IMAGE_HQ_QUALITY if high_quality else VL_IMAGE_QUALITY

    with Image.open(image_path) as img:
        original_size = img.size

        # 如果图片有透明通道(RGBA)，转为 RGB，避免 JPEG 编码失败
        if img.mode in ('RGBA', 'LA', 'P'):
            # 对于调色板模式，先转为 RGBA
            if img.mode == 'P':
                img = img.convert('RGBA')
            # 创建白色背景合成（处理透明区域）
            background = Image.new('RGB', img.size, (255, 255, 255))
            if img.mode == 'RGBA':
                background.paste(img, mask=img.split()[3])
            else:
                background.paste(img)
            img = background
        elif img.mode != 'RGB':
            img = img.convert('RGB')

        # 缩放图片（-1 或 0 表示不缩放）
        if max_size > 0:
            img.thumbnail((max_size, max_size), Image.LANCZOS)

        buffered = BytesIO()
        img.save(buffered, format='JPEG', quality=quality)

        # 如果仍然太大则进一步压缩
        if buffered.tell() > VL_IMAGE_MAX_KB * 1024:
            buffered = BytesIO()
            img.save(buffered, format='JPEG', quality=30)

        mode_tag = "[HQ]" if high_quality else ""
        result = base64.b64encode(buffered.getvalue()).decode('utf-8')
        print(f"[VL{mode_tag}] 图片编码: {original_size} -> {img.size}, quality={quality}, base64 长度: {len(result)}")
        return result


def vlm_api(text, image_base64=None, high_quality=False):
    """
    统一的视觉模型接口
    使用 OpenAI 客户端调用远程 VLM 代理端点
    
    Args:
        text: 提示词
        image_base64: 可选的 base64 图片数据（已编码），传入后直接使用不重新编码
        high_quality: 是否使用高清编码模式（仅在 image_base64 为 None 且需读取文件时生效）
    """
    api_key = "not-needed"  # 代理不校验 key
    base_url = os.getenv("VLM_BASE_URL", "http://192.168.66.43:9382/vlm/v1")
    model = os.getenv("VLM_MODEL", "gpt-4o")

    client = OpenAI(api_key=api_key, base_url=base_url, timeout=VLM_TIMEOUT_SECONDS)

    # 如果传入了 base64 则直接使用，否则读取 test.png
    img_data = image_base64 if image_base64 else encode_image("test.png", high_quality=high_quality)

    # 根据 base64 前缀自动检测图片格式，使用正确的 MIME 类型
    # PNG 以 iVBOR 开头，JPEG 以 /9j/ 开头
    mime_type = "image/png" if img_data.startswith("iVBOR") else "image/jpeg"

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{img_data}"}}
            ]
        }
    ]

    retryable_errors = (
        openai.APIConnectionError,
        openai.APITimeoutError,
        openai.RateLimitError,
        openai.InternalServerError,
    )
    for attempt in range(VLM_MAX_RETRIES):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                max_tokens=1000,
                temperature=0.01
            )
            content = response.choices[0].message.content
            if content is not None and content.strip():
                return content

            # 空响应允许有限重试。
            error = VLMServiceError("模型返回了空内容")
        except Exception as exc:
            if _is_fatal_vlm_error(exc):
                raise VLMFatalError(f"VLM 确定性错误，停止重试: {exc}") from exc
            if not isinstance(exc, retryable_errors):
                raise VLMFatalError(f"VLM 请求错误，停止重试: {exc}") from exc
            error = exc

        if attempt >= VLM_MAX_RETRIES - 1:
            print(f"调用 VLM 失败，已达到最大重试次数: {error}")
            raise VLMServiceError(f"VLM 已完成有限重试但仍不可用: {error}") from error

        delay = min(2 ** attempt, 8)
        print(f"调用 VLM 失败 (尝试 {attempt + 1}/{VLM_MAX_RETRIES}): {error}；{delay} 秒后重试")
        time.sleep(delay)


def compress_screenshot_base64(image_base64, high_quality=False, max_size=None, quality=None):
    """
    将客户端传来的原始 PNG base64 截图进行压缩后重新编码为 JPEG base64。
    用于节省 VLM token 消耗。
    
    Args:
        image_base64: 原始 base64 图片数据（PNG 或 JPEG）
        high_quality: 是否使用高清模式
        max_size: 最大边长 (px)，默认从环境变量读取
        quality: JPEG 质量 (1-100)，默认从环境变量读取
    Returns:
        压缩后的 base64 字符串
    """
    from io import BytesIO
    from PIL import Image
    import base64 as b64

    # 全局开关：禁用压缩则原图直传
    if not VL_IMAGE_COMPRESSION_ENABLED:
        max_size = -1
        quality = 95
        high_quality = False
        print("[VL] 全局压缩已禁用，截图原图直传")
    else:
        if max_size is None:
            max_size = VL_IMAGE_HQ_MAX_SIZE if high_quality else VL_IMAGE_MAX_SIZE
        if quality is None:
            quality = VL_IMAGE_HQ_QUALITY if high_quality else VL_IMAGE_QUALITY

    # 去除 data URI 前缀
    raw = image_base64
    for prefix in ['data:image/png;base64,', 'data:image/jpeg;base64,', 'data:image/jpg;base64,']:
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break

    img_data = b64.b64decode(raw)
    img = Image.open(BytesIO(img_data))
    original_size = img.size

    # 转为 RGB
    if img.mode in ('RGBA', 'LA', 'P'):
        if img.mode == 'P':
            img = img.convert('RGBA')
        background = Image.new('RGB', img.size, (255, 255, 255))
        if img.mode == 'RGBA':
            background.paste(img, mask=img.split()[3])
        else:
            background.paste(img)
        img = background
    elif img.mode != 'RGB':
        img = img.convert('RGB')

    # 缩放
    if max_size > 0:
        img.thumbnail((max_size, max_size), Image.LANCZOS)

    buffered = BytesIO()
    img.save(buffered, format='JPEG', quality=quality)

    if buffered.tell() > VL_IMAGE_MAX_KB * 1024:
        buffered = BytesIO()
        img.save(buffered, format='JPEG', quality=30)

    result = b64.b64encode(buffered.getvalue()).decode('utf-8')
    mode_tag = "[HQ]" if high_quality else ""
    print(f"[VL{mode_tag}] 截图压缩: {original_size} -> {img.size}, quality={quality}, base64 长度: {len(result)}")
    return result


# 统一的视觉模型接口
vlm = vlm_api

if __name__ == "__main__":
    print("正在测试 vlm_api...")
    try:
        result = vlm_api("请问这张图片里有什么。")
        print("测试成功！模型返回结果：")
        print(result)
    except Exception as e:
        print(f"测试失败: {e}")