import os
import json
import base64
import re
import pyautogui
from io import BytesIO
from PIL import Image
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()


class OcrDetector:
    """
    通过远程代理调用 OCR 模型，将视觉文字转化为物理像素坐标。
    API 格式与 LLM/VLM 一致，使用 OpenAI 客户端连接远程端点。
    """

    def __init__(self):
        self.client = OpenAI(
            api_key="not-needed",                             # 代理不校验 key
            base_url=os.getenv("OCR_BASE_URL", "http://192.168.66.43:9382/ocr/v1"),
        )
        self.model = os.getenv("OCR_MODEL", "gpt-4o")

    def get_target_coords(self, image_source, target_name, max_retries=None):
        """
        核心业务：定位目标并换算坐标
        :param image_source: 可以是本地路径，也可以是 Base64 字符串
        :param target_name: 想要寻找的文字
        :param max_retries: 解析失败时最多重试次数（含首次），默认从环境变量 OCR_RETRY 读取
        """
        if max_retries is None:
            max_retries = int(os.getenv("OCR_RETRY", 3))

        # ── 1. 统一处理图片源并获取原始尺寸 ──
        if not image_source:
            print("错误：传入的 image_source 为空")
            return None

        if isinstance(image_source, str) and not image_source.startswith(('data:', 'iVBO')):
            # 文件路径
            if not os.path.exists(image_source):
                print(f"错误：找不到文件 {image_source}")
                return None
            with Image.open(image_source) as img:
                width, height = img.size
            with open(image_source, "rb") as f:
                b64_data = base64.b64encode(f.read()).decode('utf-8')
        else:
            # Base64 字符串
            raw = image_source.replace('data:image/png;base64,', '').replace('data:image/jpeg;base64,', '')
            img_data = base64.b64decode(raw)
            with Image.open(BytesIO(img_data)) as img:
                width, height = img.size
            b64_data = raw

        # ── 2. 构建 Prompt ──
        system_prompt = f"""你是一个精准的 GUI 文字定位助手。
任务：在图片中寻找文字 "{target_name}"，并返回其中心点坐标。

【输出格式要求（必须严格遵守）】：
1. 只输出一个 JSON 对象，不要包含任何其他文字、解释或 markdown 标记。
2. 请严格按照以下 JSON 格式输出：
{{
    "found": true 或 false,
    "norm_x": 整数 (如果 found 为 true，输出中心点 x 坐标；如果为 false，输出 -1),
    "norm_y": 整数 (如果 found 为 true，输出中心点 y 坐标；如果为 false，输出 -1)
}}

【示例】：
- 目标在图片正中央：{{"found": true, "norm_x": 500, "norm_y": 500}}
- 图片中没有该目标：{{"found": false, "norm_x": -1, "norm_y": -1}}

【警告】：
- 不要输出文本框的四个角坐标！
- 只输出一个中心点坐标！
- 坐标值必须是 0-1000 之间的整数！
- 不要使用引号包裹数字或布尔值！"""

        # ── 3. 重试循环 ──
        last_error = ""
        for attempt in range(max_retries):
            current_prompt = system_prompt
            if attempt > 0:
                current_prompt += f"\n\n【上一次输出错误】：{last_error}\n请根据错误信息修正你的输出，严格按照要求的 JSON 格式重新输出。"

            try:
                print(f"[OCR] 正在通过代理定位: {target_name} (尝试 {attempt + 1}/{max_retries}) ...")
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": current_prompt},
                                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_data}"}},
                            ],
                        }
                    ],
                    temperature=0.01,
                )
                content = response.choices[0].message.content
                if not content or not content.strip():
                    last_error = "模型返回了空内容"
                    print(last_error)
                    continue

                # ── 4. 解析 JSON ──
                clean = content.strip()
                # 移除可能的 markdown 代码块标记
                if "```json" in clean:
                    clean = clean.split("```json")[1].split("```")[0].strip()
                elif "```" in clean:
                    clean = clean.split("```")[1].split("```")[0].strip()

                match = re.search(r'\{.*\}', clean, re.DOTALL)
                if not match:
                    last_error = f"无法从响应中提取 JSON: {content[:100]}..."
                    print(last_error)
                    continue

                try:
                    json_str = match.group().replace("'", '"')
                    json_str = json_str.replace("True", "true").replace("False", "false")
                    data = json.loads(json_str)
                except Exception as e:
                    # 正则 fallback
                    print(f"警告: JSON 解析失败 ({e})，尝试正则提取")
                    if "false" in clean.lower():
                        print(f"[OCR] 模型报告：未找到目标 '{target_name}'")
                        return None
                    xm = re.search(r'"?norm_x"?\s*:\s*(-?\d+(?:\.\d+)?)', clean)
                    ym = re.search(r'"?norm_y"?\s*:\s*(-?\d+(?:\.\d+)?)', clean)
                    if xm and ym:
                        data = {"found": True, "norm_x": float(xm.group(1)), "norm_y": float(ym.group(1))}
                    else:
                        nums = re.findall(r'-?\d+(?:\.\d+)?', match.group())
                        if len(nums) >= 2:
                            data = {"found": True, "norm_x": float(nums[0]), "norm_y": float(nums[1])}
                        else:
                            last_error = "JSON 解析失败且无法提取数字"
                            print(last_error)
                            continue

                found = data.get("found", True)
                if not found or str(found).lower() == "false":
                    print(f"[OCR] 模型报告：未找到目标 '{target_name}'")
                    return None

                norm_x = float(data.get("norm_x", -1))
                norm_y = float(data.get("norm_y", -1))
                if norm_x == -1 and norm_y == -1:
                    print(f"[OCR] 模型报告：未找到目标 '{target_name}'")
                    return None

                # 校验
                if ',' in str(norm_x) or ',' in str(norm_y):
                    last_error = f"坐标值包含逗号（输出了文本框坐标序列）: norm_x={norm_x}, norm_y={norm_y}"
                    print(last_error)
                    continue
                if not (0 <= norm_x <= 1000) or not (0 <= norm_y <= 1000):
                    last_error = f"坐标超出 0-1000 范围: norm_x={norm_x}, norm_y={norm_y}"
                    print(last_error)
                    continue

                # ── 5. 换算为物理像素 ──
                real_x = int(round((norm_x / 1000.0) * width))
                real_y = int(round((norm_y / 1000.0) * height))

                return {
                    "x": real_x,
                    "y": real_y,
                    "debug": f"图片:{width}x{height}, 归一化:[{norm_x},{norm_y}]",
                }

            except Exception as e:
                last_error = f"API 调用异常: {e}"
                print(last_error)
                if attempt < max_retries - 1:
                    continue
                else:
                    print(f"[OCR] 定位失败，已达到最大重试次数: {e}")
                    return None

        print(f"[OCR] 定位目标 {target_name} 失败，已重试 {max_retries} 次。")
        return None

    def get_screen_text_map(self):
        """
        获取当前屏幕文字与物理坐标的映射业务（简化版，通过 OCR 代理一次性获取）。
        Returns: { "文字内容": [中心x, 中心y], ... }
        """
        text_map = {}
        # 截取屏幕
        screenshot = pyautogui.screenshot()
        img_byte_arr = BytesIO()
        screenshot.save(img_byte_arr, format='PNG')
        b64_data = base64.b64encode(img_byte_arr.getvalue()).decode('utf-8')

        prompt = (
            '请识别这张图片中所有的可见文字，输出 JSON 数组，每个元素包含 "text"(文字内容) '
            '和 "norm_x"(中心点归一化x,0-1000) 和 "norm_y"(中心点归一化y,0-1000)。'
            '只输出 JSON，不要其他内容。格式：[{"text":"...","norm_x":...,"norm_y":...}, ...]'
        )

        try:
            print("[OCR] 正在通过代理获取全屏文字映射...")
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_data}"}},
                        ],
                    }
                ],
                temperature=0.01,
            )
            content = response.choices[0].message.content or "[]"
            clean = content.strip()
            if "```json" in clean:
                clean = clean.split("```json")[1].split("```")[0].strip()
            elif "```" in clean:
                clean = clean.split("```")[1].split("```")[0].strip()

            items = json.loads(clean)
            img_width, img_height = screenshot.size
            for item in items:
                text = item.get("text", "")
                nx = item.get("norm_x", 0)
                ny = item.get("norm_y", 0)
                cx = int(round((nx / 1000.0) * img_width))
                cy = int(round((ny / 1000.0) * img_height))
                if text and text not in text_map:
                    text_map[text] = [cx, cy]
        except Exception as e:
            print(f"获取全屏文字映射失败: {e}")

        return text_map


# ==========================================
# 全局 OCR 实例配置
# ==========================================
ocr = OcrDetector()


# --- 完整测试入口 ---
if __name__ == "__main__":
    test_image = "test.png"
    target = "此电脑"

    result = ocr.get_target_coords(test_image, target)

    if result:
        print("\n" + "=" * 30)
        print(f"目标【{target}】定位成功！")
        print(f"物理像素坐标: X={result['x']}, Y={result['y']}")
        print(f"调试信息: {result['debug']}")
        print("=" * 30)
        print(f"现在你可以直接执行: pyautogui.click({result['x']}, {result['y']})")
    else:
        print("\n定位失败，请检查网络或图片内容。")
