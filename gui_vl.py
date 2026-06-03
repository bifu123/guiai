# gui_vl.py
import base64
import time
import os
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()


def encode_image(image_path):
    from io import BytesIO
    from PIL import Image

    with Image.open(image_path) as img:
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

        buffered = BytesIO()
        img.save(buffered, format='JPEG', quality=95)
        return base64.b64encode(buffered.getvalue()).decode('utf-8')


def vlm_api(text, image_base64=None):
    """
    统一的视觉模型接口
    使用 OpenAI 客户端调用远程 VLM 代理端点
    """
    api_key = "not-needed"  # 代理不校验 key
    base_url = os.getenv("VLM_BASE_URL", "http://192.168.66.43:9382/vlm/v1")
    model = os.getenv("VLM_MODEL", "gpt-4o")

    client = OpenAI(api_key=api_key, base_url=base_url)

    # 如果传入了 base64 则直接使用，否则读取 test.png
    img_data = image_base64 if image_base64 else encode_image("test.png")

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

    max_retries = 10
    for attempt in range(max_retries):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                max_tokens=1000,
                temperature=0.01
            )
            content = response.choices[0].message.content
            if content is None or content.strip() == "":
                raise ValueError("模型返回了空内容，可能是限流导致的降级响应")
            return content
        except Exception as e:
            if attempt < max_retries - 1:
                print(f"调用模型失败 (尝试 {attempt + 1}/{max_retries}): {e}")
                print("等待 2 秒后重试...")
                time.sleep(2)
            else:
                print(f"调用模型失败，已达到最大重试次数: {e}")
                raise e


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
