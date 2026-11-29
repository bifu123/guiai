# 怎样更换视觉模型（VLM）

> 文件名暂时保留以兼容已有链接。当前版本没有独立 OCR 或 LLM 配置。

本项目只通过 `gui_vl.py` 调用模型。VLM 同时负责理解用户目标、观察屏幕、输出动作和归一化坐标，以及完成前终检。执行器仅接收坐标并执行动作，不提供 UIA、UIAutomator 或 OCR 定位。

## 1. 接口要求

模型服务应兼容 OpenAI Chat Completions，并接受以下两类输入：

- 文本 Prompt；
- `image_url` 中的 Base64 PNG/JPEG 截图。

模型需要稳定输出 `Thought` 和 `Action` JSON，并能根据截图给出 0-1000 范围的 `norm_x`、`norm_y`。仅支持文本的模型不能用于当前主链路。

## 2. 切换步骤

在项目根目录的 `.env` 中修改：

```env
VLM_BASE_URL=http://your-vlm-endpoint/v1
VLM_MODEL=your-vision-model
VLM_TIMEOUT_SECONDS=90
VLM_MAX_RETRIES=3
```

无需修改 `gui_vl.py`。如果服务需要独立鉴权，应在代理侧管理密钥，避免将密钥写入源码。

## 3. 图像质量配置

```env
VL_IMAGE_COMPRESSION_ENABLED=true
VL_IMAGE_MAX_SIZE=1024
VL_IMAGE_QUALITY=85
VL_IMAGE_HQ_MAX_SIZE=2048
VL_IMAGE_HQ_QUALITY=92
VL_IMAGE_MAX_KB=500
```

默认连续定位失败后使用高清模式。若 `VL_IMAGE_COMPRESSION_ENABLED=false`，所有请求直接使用原图，高清切换不再产生差异。

## 4. 验证新模型

先执行静态检查，再执行真实视觉请求：

```bash
python -m compileall .
python test.py
```

然后使用安全的测试桌面回归以下场景：

1. 单个大按钮和桌面图标；
2. 小字、小图标及相似目标；
3. 浏览器、自绘界面和输入框；
4. 上下左右滚动及滚动后的新坐标；
5. Android 点击、长按和系统按键；
6. 无法完成时转人工，而不是盲目点击。

重点记录任务成功率、误点击率、响应时间和单任务模型调用次数。不要仅以“模型能返回 JSON”作为可上线依据。
