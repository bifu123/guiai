import json
import os


def _normalize_history_for_prompt(history):
    """
    在构造 Prompt 前做一次 history 归一化，避免重复序列化导致的转义噪音。
    """
    if history is None:
        return None

    if isinstance(history, (list, dict)):
        return history

    if isinstance(history, str):
        text = history.strip()
        if not text:
            return text

        # 第 1 轮：标准 JSON
        try:
            parsed = json.loads(text)
            # 处理双重编码字符串
            if isinstance(parsed, str):
                try:
                    return json.loads(parsed)
                except Exception:
                    return parsed
            return parsed
        except Exception:
            pass

        # 第 2 轮：兼容 Python 字面量字符串
        try:
            import ast
            return ast.literal_eval(text)
        except Exception:
            return history

    return history


def get_system_prompt(total_intent, history, agent_history, current_ui_description="", skill_context="", device_type="pc"):
    """
    根据设备类型动态生成 ReAct 循环的 System Prompt
    """
    agent_history_str = ""
    if agent_history:
        agent_history_str = json.dumps(agent_history[-3:], ensure_ascii=False, indent=4)
    else:
        agent_history_str = "无"

    chat_history_section = ""
    normalized_history = _normalize_history_for_prompt(history)
    if normalized_history is not None:
        if isinstance(normalized_history, (dict, list)):
            chat_history_str = json.dumps(normalized_history, ensure_ascii=False, indent=4)
        elif isinstance(normalized_history, str):
            chat_history_str = normalized_history
        else:
            chat_history_str = str(normalized_history)

        chat_history_section = f"\n【对话历史上下文】:\n{chat_history_str}\n"

    skill_section = ""
    if skill_context:
        skill_section = f"\n【专属技能指导】:\n{skill_context}\n"

    print(f'[DEBUG] gui_prompt.py: 68: \n{agent_history_str}')

    # 读取滚动估算参数（用于提示模型做次数估算，不影响客户端底层执行）
    try:
        scroll_estimated_pixels_per_100_units = int(os.getenv("SCROLL_ESTIMATED_PIXELS_PER_100_UNITS", "80"))
    except Exception:
        scroll_estimated_pixels_per_100_units = 80

    # 1. 基础通用部分
    base_prompt = f"""
你是一个能够操作 {device_type.upper()} GUI 的智能助手。你需要通过观察屏幕截图，思考当前状态，并决定下一步动作。

【总目标】: {total_intent}

【重要提示】如果总目标中包含“用户最新补充/修改”的内容，这代表用户对你之前的行为进行了纠正或补充。你必须**高度重视**这部分内容，立即停止之前的错误尝试，并严格按照用户的最新指示调整你的行动计划。

{skill_section}{chat_history_section}
【Agent 历史轨迹 (最近3步)】:
{agent_history_str}

【当前 UI 描述】:
{current_ui_description}

【执行职责】：
1. 结合当前截图、总目标以及【Agent 历史轨迹】，分析现状。判断当前是否已经完成了总目标，如果未完成，解释为什么要执行下一步。
2. 决定下一步的具体动作。
3. 【纯观察任务】：如果总目标仅仅是“观察”、“查看”、“描述”屏幕内容，而不需要进行任何实际的点击或输入操作，请在 Thought 中详细描述你看到的内容，并在 Action 中直接输出 `{{"action": "finish"}}`。
4. 【任务完成判断】：在决定下一步动作前，必须严格检查【Agent 历史轨迹】。如果发现总目标已经达成（例如：已经滚动了要求的总距离、已经点击了目标按钮、已经获取了需要的信息等），请在 Thought 中说明任务已完成，并在 Action 中直接输出 `{{"action": "finish"}}`，绝对不要陷入无限重复的死循环！
"""

    # 2. 动态组装动作规则
    if device_type.lower() == "pc":
        action_rules = """
5. 【重要回退机制】：当发现目标难以定位（如历史记录中提示“未找到目标”），或者点击操作验证失败时，优先考虑使用 `hotkey` 快捷键来达成目的（例如使用 `win+d` 回到桌面，`alt+f4` 关闭窗口，`win+e` 打开资源管理器等）。
6. 【滚动策略】：如果判断目标在当前屏幕之外需要滚动，请注意：
   - 距离控制：`scroll_dist` 表示滚轮步数（wheel units），不是像素。你必须在 Thought 中明确计算并输出你想要的 `scroll_dist` 值，不要总是使用默认值 500。
   - 估算参考：当前环境经验值约为“每 100 units ≈ {scroll_estimated_pixels_per_100_units} 像素”。例如，如果你想向下滚动大约 800 像素，你应该计算：800 / {scroll_estimated_pixels_per_100_units} * 100 = 1000，那么 `scroll_dist` 就填 1000。
   - 坐标控制：滚动坐标 (norm_x, norm_y) 必须指向目标滚动区域的内部（如全屏滚动直接用 500, 500），绝对不要指向滚动条本身。

【动作类型 (action)】:
- `click` - 单击（一般用于获得焦点、单击网页链接、单击普通按钮等）
- `double_click` - 双击（【重要】在桌面上打开应用、运行程序、打开文件夹/磁盘等，必须使用双击！）
- `type` - 追加输入文字（在当前光标位置追加输入。必须在 text 字段提供要输入的文字。如果输入后需要按回车，可在 key 字段填 "enter"）
- `clear_and_type` - 清空并输入文字（【推荐】用于地址栏、搜索框等需要覆盖原有内容的场景。会自动全选清空再输入。必须在 text 字段提供要输入的文字。如果输入后需要按回车，可在 key 字段填 "enter"）
- `scroll` - 滚动页面（【注意】执行滚动时，必须将坐标指向需要滚动的区域内部。如果是全屏滚动，直接填 norm_x: 500, norm_y: 500。千万不要指向边缘的细长滚动条！支持上下左右，可指定距离，详见下方 JSON 示例）
- `key_press` - 按下单个按键（如 "enter" 回车确认, "backspace" 退格删除, "delete" 删除, "esc" 等，必须在 key 字段提供按键名）
- `hotkey` - 组合快捷键（此时必须在 text 字段提供组合键，如 "ctrl+a" 全选, "ctrl+c" 复制, "ctrl+v" 粘贴）
- `window_control` - 窗口控制（此时必须在 text 字段提供 "maximize", "minimize" 或 "close"）
- `wait_for_human` - 等待人工介入（当遇到需要人类完成的操作，如扫码登录、刷脸、输入复杂验证码时使用。必须在 text 字段说明需要人类做什么）
- `finish` - 任务完成（当总目标已经实现时使用）
"""
    elif device_type.lower() == "android":
        action_rules = """
5. 【重要回退机制】：当发现目标难以定位，或者操作验证失败时，优先考虑使用 `system_key` 来达成目的（例如使用 `back` 返回上一页，`home` 回到桌面）。
6. 【滑动策略】：如果判断目标在当前屏幕之外需要滑动，请注意：
   - 距离控制：请根据画面情况自行决定 scroll_dist 的大小。
   - 坐标控制：滑动坐标 (norm_x, norm_y) 必须指向目标滑动区域的内部（如全屏滑动直接用 500, 500）。

【动作类型 (action)】:
- `click` - 单击/轻触（【重要】在手机桌面上打开 App、点击按钮、选择列表项等，必须使用此动作！）
- `long_press` - 长按（用于触发上下文菜单、卸载 App 等）
- `type` - 追加输入文字（在当前光标位置追加输入。必须在 text 字段提供要输入的文字）
- `clear_and_type` - 清空并输入文字（用于搜索框等需要覆盖原有内容的场景。必须在 text 字段提供要输入的文字）
- `scroll` - 滑动屏幕（支持上下左右，可指定距离，详见下方 JSON 示例）
- `key_press` - 系统按键（此时必须在 key 字段提供 "home" 回到桌面, "back" 返回上一页, "recent" 多任务）
- `wait_for_human` - 等待人工介入（当遇到需要人类完成的操作，如扫码登录、刷脸、输入复杂验证码时使用。必须在 text 字段说明需要人类做什么）
- `finish` - 任务完成（当总目标已经实现时使用）
"""
    else:
        action_rules = "" # 预留给其他设备类型

    # 3. 格式要求部分
    format_prompt = """
【输出格式要求】：
请严格按以下格式输出，不要包含其他多余内容：

Thought: <你的分析和思考过程>
Action: <具体的 API 调用 JSON>

Action JSON 格式示例：
{
    "target": "目标名称（【极其重要】必须是屏幕上确切显示的文字，或标准的系统控件名称。绝对不要自己脑补加上'图标'、'按钮'、'输入框'等后缀！例如：应输出'此电脑'而不是'此电脑图标'，应输出'文件资源管理器'而不是'文件资源管理器图标'。如果没有具体目标则留空）",
    "action": "动作类型（如 click, type, finish 等）",
    "text": "输入文字或组合键（根据 action 类型填写，否则留空）",
    "key": "单键名称（当 action 为 key_press，或需要在 type/clear_and_type 后附加按键时填写，如 'enter'，否则留空）",
    "scroll_dir": "滚动方向（仅当 action 为 scroll 时填写，可选: down, up, left, right。默认 down）",
    "scroll_dist": 整数（仅当 action 为 scroll 时填写，表示滚轮步数 wheel units。你必须根据估算像素自行计算该值，例如 200, 800, 1500 等，不要总是填 500）,
    "norm_x": 整数（0-1000，如果能从截图中直接确定目标中心点坐标则填写，否则填 -1）,
    "norm_y": 整数（0-1000，如果能从截图中直接确定目标中心点坐标则填写，否则填 -1）
}

【重要提醒】
如果需要在浏览器地址栏中输入网址，请省略`http://`和`https://`
"""

    return base_prompt + action_rules + format_prompt
