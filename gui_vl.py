# gui_vl.py
import base64
import time
import os
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()


def encode_image(image_path):
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode('utf-8')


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

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_data}"}}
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
