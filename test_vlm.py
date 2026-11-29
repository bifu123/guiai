"""VLM 连通性测试；配置只从 .env 读取，不在源码中保存密钥。"""

from gui_vl import vlm


if __name__ == "__main__":
    # 默认读取项目中的 test.png，不调用任何 LLM/OCR/UIA 接口。
    result = vlm("请观察图片，并只回复一句：VLM 图像输入正常。")
    print(result)
