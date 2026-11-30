我# 单 VLM ReAct 架构

当前实现只保留一个模型入口：VLM。没有独立 LLM 意图拆解、OCR 定位、UIA/UIAutomator 查询或元素坐标缓存。

## 1. 每轮状态机

```text
Observation：执行器返回当前截图
    ↓
Thought + Action：VLM 根据目标、最近三步历史和截图决定下一步
    ↓
Validation：本地校验设备动作白名单、必填参数和归一化坐标
    ↓
Execution：归一化坐标换算为当前截图像素坐标，发送给执行器
    ↓
Memory：Redis 写入 Thought、Action 和 Executed 记录
    ↓
下一轮重新截图，核对上一步 expected_outcome
```

`Executed` 仅说明执行器接受并完成了动作调用，不代表业务目标已经实现。VLM 必须在下一轮根据新截图判断结果，避免重复点击。

## 2. Action 核心字段

```json
{
  "target": "保存",
  "action": "click",
  "text": "",
  "key": "",
  "scroll_dir": "down",
  "scroll_dist": 500,
  "norm_x": 500,
  "norm_y": 500,
  "expected_outcome": "出现保存成功提示或返回文档界面"
}
```

点击、双击、长按、滚动和清空输入必须提供有效的 `norm_x`、`norm_y`。其他字段按动作需要填写。`finish` 和 `wait_for_human` 不需要坐标。

## 3. 完成与结果返回

所有任务统一进入 ReAct，包括截图和纯观察任务，不设置独立快速路径。

- 截图任务：系统当前轮截图就是用户需要的结果。VLM 第一轮直接输出 `finish`，不得按 PrintScreen、打开截图工具或执行其他设备动作。
- 纯观察任务：VLM 第一轮直接输出 `finish`，并在 `text` 中给出观察结论。
- 已执行动作的任务：VLM 输出 `finish` 后，先重新取一张当前屏幕（`FINISH_SCREENSHOT_ATTEMPTS` 次、间隔 `FINISH_SCREENSHOT_INTERVAL` 秒），再用这张新鲜截图调用一次 `verify_task_success`。动作后 1 秒的截图常常仍是白屏或加载中的旧画面，若不刷新会出现"文字已加载完成、图片还是旧的"错配。
- 结果：包含 `status`、`reason`、`answer`、`attempts`、`before_img`、`after_img`、`action_count` 和 `screenshot_refreshed`（结束前是否成功刷新到新画面）；`before_img` 是任务开始画面，`after_img` 是结束前刷新的当前画面，取图失败时回退为最后一张可用画面，兼容字段 `img` 等于 `after_img`。
- PC 与 Android 包装器均保留完整字段，`show_img=false` 不再清空结果图片。
- 终检未确认成功：记录失败原因并继续 ReAct，不直接宣称成功。
- 达到最大循环次数：任务失败并释放执行器锁。

## 4. 单任务增量进度

一个用户指令只启动一次 Agent。前端在等待 `POST /api/run_for_agent` 返回期间，通过 `GET /api/task_progress/{user_id}?after=N` 获取同一任务的进度，下次请求使用上次响应的 `next_seq`，不得通过重复调用 Agent 获取新状态。

- `task_started` 携带任务前截图；`action_feedback` 携带上一步思考、动作和本轮观察。
- 中间截图先缩小，再计算平均像素差异。变化大于 `SCREENSHOT_CHANGE_THRESHOLD`（默认 `0.02`）时才视为画面有明显变化；`change_ratio` 始终记录在事件中。
- 默认只推送结束图，这是刻意的：用户关心的通常是"最后做完了没有"，开始图与每一步过程图会把对话刷成图片流，且开始图与结束图往往完全相同。三个开关分别控制：
  - `SEND_BEFORE_IMAGE=0`（默认）：`task_started` 只记录任务前截图到 Redis 和 `before_img`，不推送图片；设为 `1` 才随事件发送。
  - `SEND_PROGRESS_IMAGE=0`（默认）：`action_feedback` 只发思考与文字反馈，即使画面有明显变化也不带 `img`；设为 `1` 才在变化时携带。
  - `ALWAYS_SEND_RESULT_IMAGE=1`（默认）：结束事件始终携带 `img`；设为 `0` 退回"仅画面变化才带图"。
- `task_finished`、`task_failed`、`task_interrupted` 和 `waiting_for_human` 是结束事件。`waiting_for_human` 需要用户按当前画面完成扫码或验证，因此同样携带 `img`，不要关闭。
- 默认配置下，每个任务在聊天窗口只产生一张结束图和文字结论。`before_img`、`after_img` 和每步 `change_ratio` 仍完整保存在结果与 Redis 中，复盘和前端自行渲染不受影响。需要查看完整过程（开始图 + 逐步变化图）时，把 `SEND_BEFORE_IMAGE` 与 `SEND_PROGRESS_IMAGE` 同时设为 `1`。
- 人在回路继续时保留原任务前截图和进度序号。新任务重置进度；`/end` 清理进度。

## 5. Redis 状态

| 键 | 用途 |
|---|---|
| `task:{session_id}:status` | `running`、`success`、`failed`、`interrupted`、`waiting_for_human` |
| `task:{session_id}:current_intent` | 当前目标及用户中途补充 |
| `task:{session_id}:history` | 最近动作的 Thought、Action、Observation |
| `task:{session_id}:run_id` | 防止旧任务释放新任务的锁 |
| `task:{session_id}:before_img` | 同一任务的任务前截图 |
| `task:{session_id}:progress` | 带递增 `seq` 的进度事件列表 |
| `task:{session_id}:progress_seq` | 当前进度序号，客户端以其为下次 `after` 游标 |
| `global:active_user` | 全局执行占用保护 |

不再使用 `task:{session_id}:elements`。旧坐标无法适应窗口移动、页面跳转和滚动，且会绕过当前 VLM 决策。

## 6. 失败处理

- 无有效 Action、JSON 非法、动作不支持、参数或坐标无效：在同一轮、同一截图下允许一次格式纠正；仍不合法则记录错误并立即终止，不开启下一轮。
- 配额耗尽、模型服务暂停、认证或请求参数错误：即使被负载均衡包装成 502，也立即终止，不做内层重试或外层 ReAct 重试。
- VLM 网络、普通限流或服务端故障：在明确超时内有限重试；仍不可用则终止任务，不再开启下一轮。
- 执行器返回非成功状态：记录真实错误，不当作成功。
- 扫码、刷脸、验证码或不确定的高风险操作：`wait_for_human`。
