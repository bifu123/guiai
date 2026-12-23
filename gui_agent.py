# gui_agent.py
import base64
import time
import requests
import json
import re
from io import BytesIO
from PIL import Image
from gui_image import screenshot_change_ratio, screenshots_have_changed

from gui_vl import vlm, compress_screenshot_base64, VLMError
from gui_redis import redis_manager
from gui_skills import skill_manager
from gui_prompt import get_system_prompt

import os
from dotenv import load_dotenv

load_dotenv()

gui_client_url = os.getenv("GUI_CLIENT_URL")


_SCREENSHOT_ONLY_RE = re.compile(
    r"^(?:请|麻烦|帮我|给我|现在|立即|直接)*"
    r"(?:截取|截图|截屏|截个屏|截个图|拍下|拍摄|抓取|获取)(?:一下|一张)?"
    r"(?:(?:当前|现在)?(?:整个|全部|完整|全屏)?(?:屏幕|桌面|显示器|画面)(?:的)?"
    r"(?:截图|截屏|图片|图像|画面)?)?"
    r"(?:并)?(?:返回|发送|发给|给我|上传)?(?:图片|截图|图像|画面)?$"
)


def is_screenshot_only_request(intent):
    """仅识别明确的取图并返回请求，避免把后续操作或图像理解任务短路。"""
    if not isinstance(intent, str):
        return False
    normalized = re.sub(r"[\s，。！？!?、,.；;：:~～]+", "", intent).lower()

    # “不要描述/无需分析”是在禁止额外输出，不是在请求图像理解。
    # 先移除这类限制；真正的“不要截图”不在剥离范围内，仍会被拦截。
    normalized = re.sub(
        r"[（(](?:不要|不用|无需|禁止|别)(?:描述|分析|识别|解释|说明|总结|读取|告诉我|图片|图像|截图|画面|内容|文字|或|并|与|和)+[）)]",
        "", normalized,
    )
    normalized = re.sub(
        r"(?:不要|不用|无需|禁止|别|不)(?:描述|分析|识别|解释|说明|总结|读取|告诉我)(?:描述|分析|识别|解释|说明|总结|读取|告诉我|图片|图像|截图|画面|内容|文字|或|并|与|和)*",
        "", normalized,
    )
    if not normalized:
        return False
    extra_work_markers = (
        "然后", "之后", "接着", "点击", "打开", "关闭", "输入",
        "按键", "滚动", "滑动", "启动", "搜索", "描述", "观察",
        "识别", "分析", "告诉我", "什么", "读取", "介绍", "说明",
        "总结", "解释", "判断", "是否", "有没有", "怎么", "如何",
        "为什么", "教程", "不要", "不用", "别截",
    )
    if any(marker in normalized for marker in extra_work_markers):
        return False
    if _SCREENSHOT_ONLY_RE.fullmatch(normalized):
        return True

    # 兼容“把当前屏幕截图发给我”等宾语前置说法。仅接受短而明确的
    # 取图＋返回组合；额外操作和图像理解意图已在上面排除。
    has_capture = re.search(r"截取|截图|截屏|截个屏|截个图|拍下|拍摄|抓取", normalized)
    has_return = re.search(r"返回|发送|发给|发给我|给我|上传|发过来", normalized)
    return bool(has_capture and has_return and len(normalized) <= 40)

# 从模型响应中提取并解析JSON
def parse_json_response(response_text):
    """辅助函数：从模型响应中提取并解析JSON，处理常见的转义问题"""
    if "```json" in response_text:
        json_str = response_text.split("```json")[1].split("```")[0].strip()
    elif "```" in response_text:
        json_str = response_text.split("```")[1].split("```")[0].strip()
    else:
        json_str = response_text.strip()

    # 尝试解析逻辑
    try:
        return json.loads(json_str)
    except:
        # 如果解析失败，尝试简单的正则提取（保留原有的健壮性）
        import re
        match = re.search(r'\{.*\}', json_str, re.DOTALL)
        if match:
            extracted_str = match.group()
            try:
                return json.loads(extracted_str)
            except:
                # 尝试处理单引号的情况
                try:
                    import ast
                    return ast.literal_eval(extracted_str)
                except:
                    pass
        raise

def parse_thought_and_action(response_text):
    thought = ""
    action_json = {}

    import re
    thought_match = re.search(r'Thought:\s*(.*?)(?=Action:|$)', response_text, re.DOTALL)
    if thought_match:
        thought = thought_match.group(1).strip()

    action_match = re.search(r'Action:\s*(\{.*\}|```json\s*\{.*\}\s*```|```\s*\{.*\}\s*```)', response_text, re.DOTALL)
    if action_match:
        action_str = action_match.group(1).strip()
        action_json = parse_json_response(action_str)
    else:
        try:
            action_json = parse_json_response(response_text)
        except:
            pass

    return thought, action_json

# 验证结果
def verify_task_success(screenshot_base64, user_intent):
    """
    使用视觉模型判断用户意图是否已经实现
    """
    prompt = f"""
请结合本截图，评价用户意图是否已经实现。

## 用户意图
{user_intent}

请仔细观察截图中的界面状态、打开的窗口、提示信息等，判断该意图是否已经成功完成。

如果已经实现，请严格输出 JSON 格式：
{{
    "is_success": true,
    "reason": "判断成功的理由"
}}

如果未实现，请严格输出 JSON 格式：
{{
    "is_success": false,
    "reason": "判断失败的理由"
}}
"""
    response_text = vlm(prompt, screenshot_base64)
    print(f"[DEBUG] 验证原始响应: {response_text}")
    return parse_json_response(response_text)


PC_ACTIONS = {
    "click", "double_click", "type", "clear_and_type", "scroll",
    "key_press", "hotkey", "window_control", "wait_for_human", "finish"
}
ANDROID_ACTIONS = {
    "click", "long_press", "type", "clear_and_type", "scroll",
    "key_press", "window_control", "wait_for_human", "finish"
}
COORDINATE_ACTIONS = {"click", "double_click", "long_press", "scroll", "clear_and_type"}


def validate_action(action, device_type="pc"):
    """在本地校验模型动作，避免格式错误或越界坐标直接进入执行器。"""
    if not isinstance(action, dict):
        raise ValueError("Action 必须是 JSON 对象")

    action_type = action.get("action")
    allowed_actions = ANDROID_ACTIONS if device_type.lower() == "android" else PC_ACTIONS
    if action_type not in allowed_actions:
        raise ValueError(f"不支持的 {device_type} 动作: {action_type}")

    norm_values = []
    for field in ("norm_x", "norm_y"):
        value = action.get(field, -1)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{field} 必须是数字")
        if value != -1 and not 0 <= value <= 1000:
            raise ValueError(f"{field} 必须为 -1，或位于 0-1000")
        value = int(value)
        action[field] = value
        norm_values.append(value)

    if (norm_values[0] == -1) != (norm_values[1] == -1):
        raise ValueError("norm_x 和 norm_y 必须同时提供")
    if action_type in COORDINATE_ACTIONS and norm_values == [-1, -1]:
        raise ValueError(f"{action_type} 必须提供有效的 norm_x 和 norm_y")

    if action_type == "type" and not action.get("text"):
        raise ValueError("type 必须提供 text")
    if action_type == "key_press" and not action.get("key"):
        raise ValueError("key_press 必须提供 key")
    if action_type == "hotkey" and not action.get("text"):
        raise ValueError("hotkey 必须提供 text")
    if action_type == "wait_for_human" and not action.get("text"):
        action["text"] = "请完成必要操作后通知 Agent 继续"
    if action_type == "window_control":
        if device_type.lower() == "android":
            allowed_controls = {
                "home", "back", "recents", "power", "unlock", "wake_and_unlock",
                "volume_up", "volume_down", "mute", "expand_notifications", "collapse_notifications"
            }
        else:
            allowed_controls = {"maximize", "minimize", "close"}
        if action.get("text") not in allowed_controls:
            raise ValueError(f"不支持的 {device_type} 窗口/系统控制: {action.get('text')}")

    if action_type == "scroll":
        direction = action.get("scroll_dir", "down") or "down"
        if direction not in {"down", "up", "left", "right"}:
            raise ValueError(f"不支持的滚动方向: {direction}")
        distance = action.get("scroll_dist", 500)
        if isinstance(distance, bool) or not isinstance(distance, (int, float)):
            raise ValueError("scroll_dist 必须是数字")
        distance = int(distance)
        if not 1 <= distance <= 10000:
            raise ValueError("scroll_dist 必须位于 1-10000")
        action["scroll_dir"] = direction
        action["scroll_dist"] = distance

    return action


def parse_and_validate_action(response_text, device_type="pc"):
    """把模型文本转换为唯一合法动作；由调用方决定是否需要一次格式纠正。"""
    thought, action = parse_thought_and_action(response_text)
    if not action:
        raise ValueError("未能解析出有效的 Action")
    return thought, validate_action(action, device_type)


def normalized_coords_to_pixels(action, screenshot_base64):
    """将 VLM 的 0-1000 归一化坐标换算为当前截图的物理像素坐标。"""
    norm_x, norm_y = action.get("norm_x", -1), action.get("norm_y", -1)
    if norm_x == -1 and norm_y == -1:
        return None

    raw = screenshot_base64.split(",", 1)[1] if screenshot_base64.startswith("data:") else screenshot_base64
    image_data = base64.b64decode(raw)
    with Image.open(BytesIO(image_data)) as image:
        width, height = image.size

    real_x = min(width - 1, max(0, int(round(norm_x / 1000.0 * width))))
    real_y = min(height - 1, max(0, int(round(norm_y / 1000.0 * height))))
    return [real_x, real_y]


def post_executor_action(gui_client_url, payload, timeout=30):
    """执行一个动作并检查执行器结果，避免 HTTP 成功但业务失败被忽略。"""
    response = requests.post(gui_client_url, json=payload, timeout=timeout)
    result = response.json()
    if response.status_code != 200 or result.get("status") != "success":
        raise RuntimeError(f"执行器拒绝动作: HTTP {response.status_code}, {result}")
    return result


def take_screenshot(gui_client_url, session_id, timeout=15):
    """向执行器请求一张当前屏幕；失败或服务端被占用时返回 (None, 原因)。"""
    try:
        response = requests.post(gui_client_url, json={
            "action": "screenshot", "coords": [0, 0], "session_id": session_id
        }, timeout=timeout)
    except Exception as exc:
        return None, f"请求截图失败: {exc}"
    if response.status_code == 429:
        return None, "当前有其他任务正在执行，请稍后再试"
    try:
        result = response.json()
    except Exception as exc:
        return None, f"截图响应解析失败: {exc}"
    screenshot = result.get("screenshot")
    if not screenshot:
        return None, f"获取截图失败: {result.get('detail', '未知错误')}"
    return screenshot, None


def capture_fresh_screenshot(gui_client_url, session_id, attempts=None, interval=None):
    """
    结束前重新取图：动作后 1 秒的截图常常仍是加载中的旧画面，
    终检、结果图和结束事件必须基于同一张当前画面，避免解读与图片错配。
    取不到新图时返回 None，调用方保留原有最后可用画面。
    """
    attempts = int(os.getenv("FINISH_SCREENSHOT_ATTEMPTS", "3")) if attempts is None else attempts
    interval = float(os.getenv("FINISH_SCREENSHOT_INTERVAL", "1.0")) if interval is None else interval

    latest = None
    for attempt in range(max(1, attempts)):
        screenshot, error = take_screenshot(gui_client_url, session_id)
        if screenshot:
            latest = screenshot
        elif error:
            print(f"结束前刷新截图失败(第 {attempt + 1} 次): {error}")
        if attempt < attempts - 1:
            time.sleep(interval)
    return latest


def should_emit_result_image(after_screenshot, final_change_ratio, threshold):
    """
    结束图代表用户最终看到的结论，默认必须发送；像素去重只用于中间动作事件。
    需要省流量时可设置 ALWAYS_SEND_RESULT_IMAGE=0 退回旧的仅变化时带图策略。
    """
    if not after_screenshot:
        return False
    if os.getenv("ALWAYS_SEND_RESULT_IMAGE", "1") == "1":
        return True
    return final_change_ratio is None or final_change_ratio > threshold


def should_emit_before_image():
    """
    任务开始图是否随 task_started 事件发送。
    默认不发：用户刚下指令，桌面上就是当前画面，再推一张同样的图只会造成重复刷屏。
    需要保留"任务前画面"留档的场景可设置 SEND_BEFORE_IMAGE=1。
    该开关只影响进度事件是否配图，before_img 字段照常记录，不影响前后对比与复盘。
    """
    return os.getenv("SEND_BEFORE_IMAGE", "0") == "1"


def should_emit_progress_image():
    """
    中间动作图是否随 action_feedback 事件发送。
    默认不发：动作过程改动的往往是聊天窗口里看不到的细节，每个动作都配图会把
    对话刷成图片流，用户真正关心的只有"最后做完了没有"。
    需要看逐步过程时设 SEND_PROGRESS_IMAGE=1。
    该开关只影响推送，画面变化仍会记录，思考与文字反馈照常发送。
    """
    return os.getenv("SEND_PROGRESS_IMAGE", "0") == "1"


def run_react_loop(
    initial_intent: str,
    history: list,
    max_attempts: int,
    gui_client_url: str,
    show_img: bool,
    session_id: str,
    device_type: str = "pc",
    before_screenshot: str = None,
):
    """单 VLM ReAct 主链路：观察、决策、本地校验、执行，再观察。"""
    print(f"\n>>> 开始执行单 VLM ReAct 任务: {initial_intent}")

    redis_manager.set_task_intent(session_id, initial_intent)
    print("正在匹配技能指导...")
    skill_context = skill_manager.select_skill(initial_intent)
    print("已加载专属技能指导。" if skill_context else "未匹配到特定技能，使用通用模式。")
    redis_manager.set_task_status(session_id, "running")

    task_completed = False
    loop_count = 0
    max_loops = max_attempts * 2
    consecutive_loc_failures = 0
    final_result = {"status": "failed", "reason": "达到最大循环次数"}
    existing_history = redis_manager.get_history(session_id)
    executed_action_count = sum(
        1 for record in existing_history
        if isinstance(record, dict)
        and isinstance(record.get("A"), dict)
        and record["A"].get("action") not in {None, "finish", "wait_for_human", "update_intent", "human_action"}
    )
    last_thought = ""
    last_action = {}
    screenshot_refreshed = False

    if before_screenshot:
        redis_manager.set_before_screenshot(session_id, before_screenshot)
    else:
        before_screenshot = redis_manager.get_before_screenshot(session_id)
    current_screenshot = before_screenshot
    previous_screenshot = before_screenshot
    last_emitted_screenshot = redis_manager.get_last_progress_screenshot(session_id)
    pending_action_feedback = None

    while not task_completed and loop_count < max_loops:
        current_status = redis_manager.get_task_status(session_id)
        if current_status == "failed":
            final_result = {"status": "failed", "reason": "任务已被强制终止"}
            break
        if current_status == "interrupted":
            final_result = {"status": "interrupted", "reason": "被新指令打断"}
            break

        loop_count += 1
        print(f"\n--- ReAct 循环 第 {loop_count}/{max_loops} 次 ---")
        current_intent = redis_manager.get_task_intent(session_id) or initial_intent

        # 1. 观察：每轮只取一次当前屏幕。
        current_screenshot, screenshot_error = take_screenshot(gui_client_url, session_id)
        if not current_screenshot:
            final_result = {"status": "failed", "reason": screenshot_error or "获取截图失败"}
            break

        if not before_screenshot:
            before_screenshot = current_screenshot
            redis_manager.set_before_screenshot(session_id, before_screenshot)
            previous_screenshot = current_screenshot

        if loop_count == 1 and redis_manager.get_progress_seq(session_id) == 0:
            # 任务前画面默认只记录不推送：用户刚下指令时桌面就是当前画面，
            # 再发一张图上屏会和随后的结束图重复。需要留档时设 SEND_BEFORE_IMAGE=1。
            emit_before_image = should_emit_before_image()
            redis_manager.add_progress(
                session_id, "task_started",
                observation=(
                    "任务已开始，已记录任务前屏幕"
                    if emit_before_image else
                    "任务已开始，已记录任务前屏幕（按配置不推送开始图）"
                ),
                image_changed=emit_before_image,
                image=before_screenshot if emit_before_image else None,
                action_count=executed_action_count,
            )
            # 无论如何都视为"已发出"的基准：关闭开始图时，靠它让结束图与上一张已发图比较。
            last_emitted_screenshot = before_screenshot

        # 上一轮动作在此核对画面；相同画面只发文字，变化时才携带新图。
        if pending_action_feedback:
            change_ratio = screenshot_change_ratio(previous_screenshot, current_screenshot)
            threshold = float(os.getenv("SCREENSHOT_CHANGE_THRESHOLD", "0.02"))
            image_changed = change_ratio > threshold
            # 中间图默认不推送：只在用户明确要求查看逐步过程时才配图。
            send_progress_image = image_changed and should_emit_progress_image()
            action_info = pending_action_feedback["action"]
            observation = (
                f"动作 {action_info.get('action')} 已提交；画面有明显变化"
                if image_changed else
                f"动作 {action_info.get('action')} 已提交；画面未出现明显变化"
            )
            redis_manager.add_progress(
                session_id, "action_feedback",
                thought=pending_action_feedback["thought"],
                action=action_info,
                observation=observation,
                image_changed=send_progress_image,
                image=current_screenshot if send_progress_image else None,
                change_ratio=change_ratio,
                action_count=executed_action_count,
            )
            if send_progress_image:
                last_emitted_screenshot = current_screenshot
            pending_action_feedback = None

        previous_screenshot = current_screenshot

        # 纯截图在客户端返回图片时即已完成，无需再让 VLM 对同一图片决策 finish。
        # 只短路明确的全句匹配；带操作、描述或分析要求的请求仍进入正常 ReAct。
        if loop_count == 1 and is_screenshot_only_request(current_intent):
            thought = "当前截图就是用户要求的结果，无需模型决策或设备动作。"
            action = {"action": "finish", "text": "已截取当前屏幕。"}
            last_thought = thought
            last_action = action
            task_completed = True
            final_result = {
                "status": "success", "reason": "已获取当前屏幕截图",
                "answer": action["text"], "attempts": loop_count,
                "thought": thought, "img": current_screenshot,
                "screenshot_refreshed": False,
            }
            redis_manager.set_task_status(session_id, "success")
            redis_manager.add_history(session_id, thought, action, "Success: 已获取当前屏幕截图")
            print()
            print("检测到纯截图请求，直接返回当前截图，不调用 VLM。")
            break

        agent_history = redis_manager.get_history(session_id)
        use_hq = consecutive_loc_failures >= 2
        model_image = compress_screenshot_base64(current_screenshot, high_quality=use_hq)

        # 2. 决策：同一个 VLM 同时输出动作、坐标和预期结果。
        prompt = get_system_prompt(
            current_intent, history, agent_history,
            skill_context=skill_context, device_type=device_type
        )
        try:
            response_text = vlm(prompt, model_image)
            if redis_manager.get_task_status(session_id) == "interrupted":
                final_result = {"status": "interrupted", "reason": "被新指令打断"}
                break
            print(f"[DEBUG] ReAct 原始响应:\n{response_text}")
            try:
                thought, action = parse_and_validate_action(response_text, device_type)
            except (ValueError, TypeError) as protocol_error:
                # 只允许同一轮、同一截图纠正一次，不开启新的 ReAct 循环。
                print(f"VLM 输出格式待纠正: {protocol_error}")
                correction_prompt = f"""
你刚才的 GUI Agent 响应不符合输出协议。请只纠正格式，不重新观察，不扩展任务。

【总目标】
{current_intent}

【发现错误】
{protocol_error}

【原始响应】
{response_text}

【纠正规则】
1. 只输出一个 Thought 和一个 Action JSON，不得输出 Markdown 正文或其他说明。
2. 如果原始响应已经完成了屏幕观察，或当前截图已经满足截图目标，输出：
   Thought: 当前截图已满足目标
   Action: {{"action": "finish", "text": "在这里保留原始响应中的完整观察结论"}}
3. 如果原始响应是在准备操作界面，则保留原操作意图并修正为合法 Action；click、double_click、long_press、scroll、clear_and_type 必须提供 0-1000 的 norm_x 和 norm_y。
4. 不得把截图任务转换为 PrintScreen、hotkey、点击或打开截图工具。
"""
                response_text = vlm(correction_prompt, model_image)
                if redis_manager.get_task_status(session_id) == "interrupted":
                    final_result = {"status": "interrupted", "reason": "被新指令打断"}
                    break
                print(f"[DEBUG] ReAct 格式纠正响应:\n{response_text}")
                thought, action = parse_and_validate_action(response_text, device_type)

            action_type = action.get("action")
            last_thought = thought
            last_action = action
            print(f"Thought: {thought}")
            print(f"Action: {action}")
        except VLMError as exc:
            # 内层已经完成有限重试；配额、认证和重试耗尽不得再触发外层 ReAct。
            reason = f"VLM 调用终止: {exc}"
            print(reason)
            redis_manager.add_history(session_id, "VLM 调用终止", {}, f"Failed: {reason}")
            final_result = {"status": "failed", "reason": reason, "attempts": loop_count}
            break
        except Exception as exc:
            # 无 Action、JSON 非法、动作或坐标不合法均是本轮协议失败，禁止盲目重复请求。
            reason = f"VLM 响应或动作协议错误: {exc}"
            print(reason)
            redis_manager.add_history(session_id, "VLM 响应或动作协议错误", {}, f"Failed: {exc}")
            final_result = {"status": "failed", "reason": reason, "attempts": loop_count}
            break

        # 3. 完成前终检；首轮 finish 的截图/观察任务直接返回，不做额外模型调用。
        if action_type == "finish":
            completion_reason = "任务完成"
            # 决策用的截图可能拍于动作后 1 秒，页面/动画仍在变化（例如首次加载 WebGL 网站）。
            # 结束前重新取一张当前屏幕，让终检、结果图和结束事件都基于同一张新鲜画面，
            # 避免出现"文字说已加载完成、图片还是白屏或桌面"的错配。
            fresh_screenshot = capture_fresh_screenshot(gui_client_url, session_id)
            screenshot_refreshed = bool(fresh_screenshot)
            if fresh_screenshot:
                current_screenshot = fresh_screenshot
                print("结束前刷新截图: 成功")
            else:
                print("结束前刷新截图: 失败，沿用最后一张可用画面")
            has_action_history = any(
                isinstance(record, dict)
                and isinstance(record.get("A"), dict)
                and record["A"].get("action") not in {None, "finish", "wait_for_human", "update_intent"}
                for record in agent_history
            )
            if executed_action_count > 0 or has_action_history:
                try:
                    verification = verify_task_success(current_screenshot, current_intent)
                    if not verification.get("is_success", False):
                        reason = verification.get("reason", "VLM 终检未确认目标完成")
                        redis_manager.add_history(session_id, thought, action, f"Failed: {reason}")
                        continue
                    completion_reason = verification.get("reason", completion_reason)
                except VLMError as exc:
                    reason = f"完成终检时 VLM 调用终止: {exc}"
                    redis_manager.add_history(session_id, thought, action, f"Failed: {reason}")
                    final_result = {"status": "failed", "reason": reason, "attempts": loop_count}
                    break
                except Exception as exc:
                    reason = f"完成终检响应协议错误: {exc}"
                    redis_manager.add_history(session_id, thought, action, f"Failed: {reason}")
                    final_result = {"status": "failed", "reason": reason, "attempts": loop_count}
                    break

            task_completed = True
            final_result = {
                "status": "success", "reason": completion_reason,
                "answer": action.get("text") or thought,
                "attempts": loop_count, "thought": thought,
                "img": current_screenshot,
                "screenshot_refreshed": screenshot_refreshed,
            }
            redis_manager.set_task_status(session_id, "success")
            redis_manager.add_history(session_id, thought, action, f"Success: {completion_reason}")
            break

        if action_type == "wait_for_human":
            human_task = action.get("text", "请完成必要的操作")
            redis_manager.add_history(session_id, thought, action, "Waiting: 等待人类完成操作")
            redis_manager.set_task_status(session_id, "waiting_for_human")
            final_result = {
                "status": "waiting_for_human", "reason": human_task,
                "answer": human_task, "session_id": session_id,
                "attempts": loop_count, "img": current_screenshot
            }
            break

        # 4. 定位：只使用本轮 VLM 坐标，不读取旧坐标，不调用 UIA/OCR。
        target_name = action.get("target", "")
        try:
            coords = normalized_coords_to_pixels(action, current_screenshot)
        except Exception as exc:
            coords = None
            print(f"VLM 坐标换算失败: {exc}")

        if action_type in COORDINATE_ACTIONS and not coords:
            consecutive_loc_failures += 1
            message = f"VLM 未提供可用的归一化坐标，无法执行 {action_type}"
            print(message)
            redis_manager.add_history(session_id, thought, action, f"Failed: {message}")
            continue

        req_data = {
            "action": action_type,
            "coords": coords or [0, 0],
            "text": action.get("text", ""),
            "key": action.get("key", ""),
            "session_id": session_id,
            "scroll_dir": action.get("scroll_dir"),
            "scroll_dist": action.get("scroll_dist")
        }

        # 5. 执行：普通动作不在此处再次调用模型，下一张截图即为反馈。
        try:
            if action_type == "clear_and_type" and device_type.lower() != "android":
                post_executor_action(gui_client_url, {
                    "action": "click", "coords": coords, "session_id": session_id
                })
                time.sleep(0.5)
                post_executor_action(gui_client_url, {
                    "action": "hotkey", "coords": coords, "text": "ctrl+a", "session_id": session_id
                })
                time.sleep(0.5)
                post_executor_action(gui_client_url, {
                    "action": "key_press", "coords": coords, "key": "backspace", "session_id": session_id
                })
                time.sleep(0.5)
                req_data["action"] = "type"

            post_executor_action(gui_client_url, req_data)
            key_to_press = action.get("key", "")
            if action_type in {"type", "clear_and_type"} and key_to_press:
                time.sleep(0.5)
                post_executor_action(gui_client_url, {
                    "action": "key_press", "coords": coords or [0, 0],
                    "key": key_to_press, "session_id": session_id
                })
            executed_action_count += 1
            consecutive_loc_failures = 0
            print(f"动作已提交执行器: {action_type}，目标: {target_name or 'None'}，坐标: {coords or [0, 0]}")
        except Exception as exc:
            redis_manager.add_history(session_id, thought, action, f"Failed: 执行动作异常 {exc}")
            redis_manager.add_progress(
                session_id, "action_failed", thought=thought, action=action,
                observation=f"执行动作异常: {exc}", image_changed=False,
                action_count=executed_action_count,
            )
            continue

        if redis_manager.get_task_status(session_id) == "interrupted":
            final_result = {"status": "interrupted", "reason": "被新指令打断"}
            break

        time.sleep(2)
        expected_outcome = action.get("expected_outcome", "产生与当前目标一致的可观察变化")
        observation = f"Executed: {action_type}; 下一张截图必须核对预期结果: {expected_outcome}"
        redis_manager.add_history(session_id, thought, action, observation)
        pending_action_feedback = {"thought": thought, "action": action}

    if not task_completed and final_result.get("status") == "failed":
        redis_manager.set_task_status(session_id, "failed")

    # before_img 固定为任务开始画面，after_img 为最后一张可用画面（finish 时已刷新为当前画面）。
    # show_img 仅保留 API 兼容；调用方即使传 false，也不会丢失已经获得的结果图片。
    after_screenshot = current_screenshot or before_screenshot
    final_result.update({
        "before_img": before_screenshot,
        "after_img": after_screenshot,
        "img": after_screenshot,
        "action_count": executed_action_count,
    })
    final_result.setdefault("attempts", loop_count)

    # 单任务只写一条结束事件。结束图是用户最终结论，默认必须随结束事件发送；
    # 像素去重只用于中间动作事件，否则"文字说加载完成、却没有配图"会误导用户。
    final_status = final_result.get("status", "failed")
    terminal_event = {
        "success": "task_finished",
        "failed": "task_failed",
        "interrupted": "task_interrupted",
        "waiting_for_human": "waiting_for_human",
    }.get(final_status, "task_finished")
    threshold = float(os.getenv("SCREENSHOT_CHANGE_THRESHOLD", "0.02"))
    final_change_ratio = (
        screenshot_change_ratio(last_emitted_screenshot, after_screenshot)
        if after_screenshot else None
    )
    final_image_changed = bool(
        after_screenshot
        and (final_change_ratio is None or final_change_ratio > threshold)
    )
    emit_result_image = should_emit_result_image(after_screenshot, final_change_ratio, threshold)
    redis_manager.add_progress(
        session_id,
        terminal_event,
        thought=final_result.get("thought") or last_thought,
        action=last_action,
        observation=final_result.get("answer") or final_result.get("reason") or "任务已结束",
        image_changed=final_image_changed,
        image=after_screenshot if emit_result_image else None,
        change_ratio=final_change_ratio,
        action_count=executed_action_count,
    )

    return final_result


import uuid

def run_agent_task(user_id: str, intent: str, history: list, max_attempts: int=5, gui_client_url: str=os.getenv("GUI_CLIENT_URL"), show_img: bool=False, device_type: str="pc"):
    print(f"========== 开始执行总任务: {intent} ==========")

    session_id = str(user_id)
    current_run_id = str(uuid.uuid4())
    print(f"任务 Session ID (User ID): {session_id}, Run ID: {current_run_id}")

    # 处理强制结束指令
    if intent.strip() == "/end":
        print(f"收到强制结束指令，正在清理用户 {session_id} 的所有任务状态...")
        redis_manager.set_task_status(session_id, "failed")
        try:
            # 清理所有相关的 Redis 键
            redis_manager.redis_client.delete(f"task:{session_id}:history")
            redis_manager.redis_client.delete(f"task:{session_id}:current_intent")
            redis_manager.redis_client.delete(f"task:{session_id}:summary")
            redis_manager.reset_task_progress(session_id)

            # 释放全局占用锁
            redis_manager.clear_global_active_user(session_id)

            # 释放执行器锁
            requests.post(gui_client_url, json={
                "action": "release_lock",
                "coords": [0, 0],
                "session_id": session_id
            }, timeout=3)
        except Exception as e:
            print(f"清理任务状态时发生异常: {e}")
        return {"status": "success", "reason": "已强制结束当前任务并清理所有状态"}

    # --- 全局保护性拒绝机制 ---
    active_user = redis_manager.get_global_active_user()
    if active_user and active_user != session_id:
        # 检查占用者是否真的在运行任务
        active_user_status = redis_manager.get_task_status(active_user)
        if active_user_status in ["running", "waiting_for_human"]:
            print(f"全局保护触发: 用户 {session_id} 的请求被拒绝，因为 {active_user} 正在占用 Agent (状态: {active_user_status})")
            return {"status": "failed", "reason": f"Agent 正在为其他用户执行任务，请稍后再试"}
        else:
            # 如果占用者的状态不是 running/waiting，说明可能是残留的锁，强制清除
            print(f"发现残留的全局锁 (用户 {active_user} 状态为 {active_user_status})，强制清除。")
            redis_manager.redis_client.delete("global:active_user")

    # 检查状态 (保护性拒绝或动态更新)
    status = redis_manager.get_task_status(session_id)
    if status == "running":
        print(f"用户 {session_id} 有任务正在执行中，准备打断并接管...")
        # 1. 获取旧意图并融合
        old_intent = redis_manager.get_task_intent(session_id) or ""
        merged_intent = f"最初目标：{old_intent}\n用户最新补充/修改：{intent}"
        print(f"融合后的新意图:\n{merged_intent}")

        # 2. 更新意图并标记打断状态
        redis_manager.set_task_intent(session_id, merged_intent)
        redis_manager.set_task_status(session_id, "interrupted")

        # 3. 等待旧循环退出 (最多等待 15 秒)
        wait_time = 0
        while wait_time < 15:
            # 如果旧循环已经退出，它可能还没来得及改状态，但我们自己接管后会重新设为 running
            # 这里我们主要靠时间延迟让旧循环有机会检测到 interrupted 并 break
            time.sleep(1)
            wait_time += 1
            print(f"等待旧任务退出... ({wait_time}s)")
            # 简单起见，等待 3 秒通常足够旧循环在下一次检查时退出
            if wait_time >= 3:
                break

        # 4. 写入历史记录，确保在旧任务退出后写入，避免被旧任务的动作结果覆盖
        redis_manager.add_history(session_id, "系统通知", {"action": "update_intent"}, f"用户下达了新指令，重新评估规划: {intent}")

        print("接管控制权，启动新的 ReAct 循环...")
        # 重新设置为 running，开始新的循环
        redis_manager.set_task_status(session_id, "running")
        redis_manager.redis_client.set(f"task:{session_id}:run_id", current_run_id)
        # 注意：这里直接调用 run_react_loop，它会继续使用之前的 history
        result = run_react_loop(merged_intent, history, max_attempts, gui_client_url, show_img, session_id, device_type)
        return result

    elif status == "waiting_for_human":
        print("人类已完成操作，继续执行任务...")
        # 保留原任务历史、进度序号和任务前截图。
        redis_manager.add_history(session_id, "人类介入", {"action": "human_action"}, "Success: 人类已完成操作")
    elif status in ["success", "failed"]:
        print(f"任务已结束 (状态: {status})，将作为新任务重新开始。")
        try:
            redis_manager.redis_client.delete(f"task:{session_id}:history")
        except Exception:
            pass

    # running 已在上方接管；waiting_for_human 属于同一任务。其他状态均开启新进度流。
    if status != "waiting_for_human":
        redis_manager.reset_task_progress(session_id)

    def fail_before_react(reason):
        redis_manager.set_task_status(session_id, "failed")
        redis_manager.add_progress(
            session_id, "task_failed", observation=reason,
            image_changed=False, action_count=0,
        )
        return {
            "status": "failed", "reason": reason, "attempts": 0,
            "before_img": None, "after_img": None, "img": None,
            "action_count": 0,
        }

    initial_screenshot = None
    try:
        # 新任务利用这次锁检查同时记录 before；人在回路继续时不覆盖原 before。
        print("正在检查服务端是否空闲...")
        try:
            check_res = requests.post(gui_client_url, json={
                "action": "screenshot",
                "coords": [0, 0],
                "session_id": session_id
            }, timeout=10)
            if check_res.status_code == 429:
                print("服务端返回 429: 当前有其他任务正在执行，放弃本次任务")
                return fail_before_react("当前有其他任务正在执行，请稍后再试")
            check_result = check_res.json()
            if status != "waiting_for_human":
                initial_screenshot = check_result.get("screenshot")
        except Exception as e:
            print(f"检查服务端状态失败: {e}")
            return fail_before_react(f"无法连接到执行器服务端: {e}")

        # 获取全局占用锁
        redis_manager.set_global_active_user(session_id)
        redis_manager.redis_client.set(f"task:{session_id}:run_id", current_run_id)

        # 直接使用 ReAct 循环处理总任务；继续人工任务时传 None，从 Redis 读取原任务前截图。
        result = run_react_loop(
            intent, history, max_attempts, gui_client_url, show_img,
            session_id, device_type, before_screenshot=initial_screenshot,
        )

        print("\n========== 总任务执行完毕 ==========")
        return result

    finally:
        # 检查是否仍然拥有 run_id，防止旧任务释放新任务的锁
        active_run_id = redis_manager.redis_client.get(f"task:{session_id}:run_id")
        if active_run_id and active_run_id != current_run_id:
            print(f"当前任务已被新任务接管 (run_id 不匹配)，跳过锁释放。")
        else:
            # 只有当任务真正结束（成功或失败）时，才释放锁。如果是等待人类，则保留锁（或根据业务需求决定是否释放）
            # 为了防止死锁，这里我们依然释放服务端的执行锁，因为等待人类期间不需要占用执行器
            print(f"正在释放任务 Session 锁: {session_id}")
            try:
                requests.post(gui_client_url, json={
                    "action": "release_lock",
                    "coords": [0, 0],
                    "session_id": session_id
                }, timeout=3)
            except Exception as e:
                print(f"释放锁失败 (可能服务端已关闭): {e}")

            # 释放全局占用锁 (如果任务是 waiting_for_human，则不释放，保持占用)
            current_status = redis_manager.get_task_status(session_id)
            if current_status != "waiting_for_human":
                redis_manager.clear_global_active_user(session_id)

if __name__ == "__main__":
    # 保持你的 API Key 不变
    user_id = input("请输入测试用户ID (默认 test_user_001): ") or "test_user_001"
    intent = input("请输出你的指令：")
    gui_client_url = input("请输入目标接口 (默认 http://192.168.66.42:8000/execute): ") or os.getenv("GUI_CLIENT_URL")

    mock_history = []

    response = run_agent_task(user_id=user_id, intent=intent, history=mock_history, gui_client_url=gui_client_url)
    print(json.dumps(response, ensure_ascii=False, indent=4))