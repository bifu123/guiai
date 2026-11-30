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
VL_IMAGE_MAX_SIZE=768
VL_IMAGE_QUALITY=75
VL_IMAGE_HQ_MAX_SIZE=2048
VL_IMAGE_HQ_QUALITY=92
VL_IMAGE_MAX_KB=500
```

- `VL_IMAGE_COMPRESSION_ENABLED`：压缩总开关，`false` 时所有请求直接使用原图，此时下面五个参数全部失效。这是最容易踩的坑：`VL_IMAGE_MAX_SIZE` 和 `VL_IMAGE_QUALITY` 写得再小，只要开关是 `false` 就不会生效。
- `VL_IMAGE_MAX_SIZE` / `VL_IMAGE_QUALITY`：常规模式的缩放上限与 JPEG 质量。数值越小请求 token 越少，但小字和小图标的识别率会下降。
- `VL_IMAGE_HQ_MAX_SIZE` / `VL_IMAGE_HQ_QUALITY`：连续定位失败后切换到的高清模式参数，分辨率与质量都更高，token 消耗约为常规模式的 5 倍。
- `VL_IMAGE_MAX_KB`：编码后体积上限，超出后以 `quality=30` 重新编码一次。

单个任务的 token 只由当前这一张截图决定，历史截图不会重复计费。以下为 2560×1440 截图改用不同参数的实测参考：

| 配置 | 单张图 token | 相对原图 |
|---|---|---|
| 不压缩（原图直传） | ≈2635 | — |
| 1024 / quality 85 | ≈765 | 降 71% |
| 768 / quality 75 | ≈425 | 降 84% |
| 2048 / quality 92（高清模式） | ≈2125 | 降 19% |

768/75 是速度与识别率的平衡点，适合大多数桌面场景。若出现小字号、密集列表或图标点击失败，优先回调到 `896` 或 `1024`，而不是直接关闭压缩。高清模式由 `gui_agent.py` 中 `consecutive_loc_failures >= 2` 触发，即连续两次定位失败后才启用，正常任务不会承担这部分开销。

修改 `.env` 后必须重启 Agent 服务端进程，`gui_vl.py` 在模块导入时读取这些变量，不会热更新。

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
