# Ylbot GUI Agent

基于 **单 VLM + ReAct + Redis + Client/Server** 的 GUI 自动化项目，支持 PC 和 Android。自然语言任务不再经过独立 LLM 拆解，也不使用 OCR、UIA、UIAutomator 或历史坐标缓存定位。

## 当前架构

```text
用户指令与对话历史
        ↓
API 网关（gui_server.py）
        ↓
ReAct 循环（gui_agent.py）
        ↓
获取当前截图 → VLM 同时输出动作、0-1000 归一化坐标、预期结果
        ↓
本地动作白名单与参数校验 → 换算为当前截图的物理坐标
        ↓
PC / Android 执行器 → 下一轮重新截图并核对结果
        ↓
完成前由 VLM 终检；需要扫码、验证码等操作时进入人在回路
```

所有任务统一进入 ReAct，不设置截图或观察任务的独立快速路径。当前截图已经满足目标时，VLM 应在第一轮直接 `finish`；截图任务不得执行 PrintScreen 或打开截图工具。`finish` 返回最终文本结论和本轮用于决策的原始截图，不再为结果额外截图。

普通动作执行后不再额外调用一次模型验证；下一轮的截图和历史轨迹用于判断上一步是否达到预期。执行过动作的任务在 `finish` 时进行一次 VLM 完成终检。坐标只来自当前轮 VLM，不复用旧页面坐标。

API 同时提供结构化的 `status`、`reason`、`answer`、`attempts`、`before_img`、`after_img`、`action_count` 和兼容字段 `img`，并保留旧调用方使用的 `result` 文本。`before_img` 是任务开始画面，`after_img` 是最后一张可用画面，`img` 等于 `after_img`。观察任务的真实描述写入 `answer` 和 `result`，不会因包装层或 `show_img=false` 丢弃截图。

## 单任务进度与前后截图

一个原始用户指令只调用一次 `POST /api/run_for_agent`。等待该请求期间，前端通过以下接口读取同一任务的增量进度，不得为获取新截图或思考过程重复启动 Agent：

```http
GET /api/task_progress/{user_id}?after=0
```

响应中的 `events` 只包含 `seq > after` 的记录；前端处理后，下次使用响应的 `next_seq` 作为 `after`。`done=true` 表示本轮执行已经成功、失败、被打断或正在等待人工介入。人在回路继续时沿用原任务历史、进度序号和 `before_img`，只有全新任务才重置进度。

- `task_started`：记录任务前屏幕。默认不推送开始图（`SEND_BEFORE_IMAGE=0`），设 `SEND_BEFORE_IMAGE=1` 才会随该事件发送图片。
- `action_feedback`：包含上一步的 `thought`、`action` 和本轮 `observation`；默认只发文字、不推送中间图（`SEND_PROGRESS_IMAGE=0`），设 `SEND_PROGRESS_IMAGE=1` 才会在画面有明显变化时携带 `img`。
- `action_failed`：执行器拒绝或执行异常，提供文字反馈。
- `task_finished`、`task_failed`、`task_interrupted`、`waiting_for_human`：结束事件；默认始终携带结果图（`ALWAYS_SEND_RESULT_IMAGE=1`）。
- 图片变化按缩小后的平均像素差异判断，默认阈值 `0.02`，可用 `SCREENSHOT_CHANGE_THRESHOLD` 调整。

默认配置下，聊天窗口每个任务只会收到 **一张结束图** 加文字结论，不出现开始图、中间过程图与结束图之间的重复刷屏。`before_img`、`after_img` 与各步骤的 `change_ratio` 仍完整记录在结果和 Redis 中，需要复盘或自行渲染时数据不缺失。想查看完整执行过程（开始图 + 每一步变化图）时，把 `SEND_BEFORE_IMAGE` 与 `SEND_PROGRESS_IMAGE` 同时设为 `1`。完整轮询方式见 `api_example.py`。

## 核心模块

| 文件 | 职责 |
|---|---|
| `gui_server.py` | 对外 HTTP API |
| `gui_agent.py` | ReAct 状态机、VLM 决策、动作校验、执行与完成终检 |
| `gui_prompt.py` | PC/Android 动作空间及输出约束 |
| `gui_vl.py` | 唯一的模型入口，处理图像编码、超时和有限重试 |
| `gui_redis.py` | 任务状态、历史轨迹、前后截图、增量进度、会话与全局锁 |
| `gui_skills.py` | 按任务加载技能提示 |
| `gui_client.py` | PC 截图及鼠标、键盘、窗口动作 |
| `gui_client_android.py` | Android 截图及 ADB 触控、输入和系统按键 |
| `gui_recorder.py` | 固定流程录制；录制回放不调用模型 |

## 配置

所有模型配置集中在 `.env`：

```env
VLM_BASE_URL=http://127.0.0.1:9382/vlm/v1
VLM_MODEL=gpt-4o
VLM_TIMEOUT_SECONDS=90
VLM_MAX_RETRIES=3
SCREENSHOT_CHANGE_THRESHOLD=0.02

GUI_CLIENT_URL=http://127.0.0.1:8000/execute
GUI_CLIENT_URL_ANDROID=http://127.0.0.1:8000/execute
REDIS_HOST=127.0.0.1
REDIS_PORT=6379
REDIS_DB=13
```

可选图像配置：`VL_IMAGE_COMPRESSION_ENABLED`、`VL_IMAGE_MAX_SIZE`、`VL_IMAGE_QUALITY`、`VL_IMAGE_HQ_MAX_SIZE`、`VL_IMAGE_HQ_QUALITY`、`VL_IMAGE_MAX_KB`。

详细步骤见 [如何安装配置](docs/如何安装配置.md)，模型切换见 [怎样更换视觉模型](docs/怎样更换视觉模型和OCR模型.md)。文件名暂时保留以兼容已有链接，内容仅涉及 VLM。

## 启动与测试

```bash
pip install -r requirements.txt
python gui_client.py          # 在被控 PC 上运行
python gui_server.py          # 在 Agent 服务端运行
python -m compileall .        # 静态语法检查
python test.py                # 使用 test.png 做真实 VLM 连通性测试
```

Android 执行器使用 `gui_client_android.py`。直接调用客户端进行点击测试会真实操作设备，应先在安全的测试桌面中执行。

**注意**：`dist/` 中已有 EXE 是修改前构建的旧包，仍可能包含旧定位逻辑。部署本次源码后，需要在 Windows 上重新运行 `pyinstaller --onefile --noconsole gui_client.py`，不要用旧 EXE 验证新架构。

## 动作约束

- PC：`click`、`double_click`、`type`、`clear_and_type`、`scroll`、`key_press`、`hotkey`、`window_control`、`wait_for_human`、`finish`。
- Android：`click`、`long_press`、`type`、`clear_and_type`、`scroll`、`key_press`、`window_control`、`wait_for_human`、`finish`。
- 点击、双击、长按、滚动和清空输入必须同时提供有效的 `norm_x`、`norm_y`。
- 不支持的设备动作、越界坐标和无效参数会在服务端被拒绝，不会发送给执行器。
- 客户端收到未知动作时返回 HTTP 400，不再静默成功。

## 人在回路与固定流程

Agent 遇到扫码、刷脸、复杂验证码或无法确定的高风险操作时，可返回 `wait_for_human`。状态保存在 Redis，用户完成后继续观察当前屏幕。

固定且高频的流程仍可使用录制回放；它是确定性的本地执行路径，不属于额外模型或定位兜底。详见 [录制说明](docs/录制说明.md) 和 [人在回路](docs/人在回路.md)。

## 已知边界

纯 VLM 定位依赖截图质量及模型的视觉 grounding 能力。小图标、密集列表、重复文本和复杂滚动界面应纳入回归测试。VLM 服务不可用时会快速失败，不再有其他模型或 UIA/OCR 备用链路。配额耗尽和认证失败立即终止；无效 Action 或坐标只允许在同一轮、同一截图下纠正一次，仍不合法则失败，避免内层重试与外层 ReAct 叠加请求。
