
"""
自动生成的工具模块
包含从LMCP服务器同步的工具
"""
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from causal_slicing import BotSlicer





#*************************
#                        #
#   GUI AI 操作工具       #
#                        #
#*************************


DEFAULT_GUI_SERVER_URL = "http://192.168.66.41:8001/api/run_for_agent"
DEFAULT_GUI_FLOW_URL = "http://192.168.66.41:8001/api/execute_manual_flow"
DEFAULT_GUI_CLIENT_URL_PC = "http://192.168.66.42:8000/execute"
DEFAULT_GUI_CLIENT_URL_ANDROID = "http://192.168.66.40:8000/execute"
GUI_POLL_INTERVAL = 1.0
GUI_SERVER_IMAGE_KEYS = {"before_img", "after_img", "img", "screenshot"}

# ---- GUI 通用辅助函数 ----

def _get_task_progress_url(gui_server_url, user_id):
    """由任务接口地址推导同服务的增量进度接口。"""
    server_base = str(gui_server_url).rstrip("/")
    suffix = "/api/run_for_agent"
    if server_base.endswith(suffix):
        server_base = server_base[: -len(suffix)]
    return f"{server_base}/api/task_progress/{user_id}"


def _render_progress_event(config, event):
    """把一条进度事件渲染成给上层模型阅读的文字；变化截图直接发到聊天端。"""
    import json

    if not isinstance(event, dict):
        return ""
    seq = event.get("seq", "?")
    event_name = event.get("event", "")
    lines = []
    if event.get("thought"):
        lines.append(f"[思考] {event['thought']}")
    if event.get("action"):
        action = event["action"]
        action_text = json.dumps(action, ensure_ascii=False) if isinstance(action, (dict, list)) else str(action)
        if action_text and action_text not in ("{}", "[]"):
            lines.append(f"[动作] {action_text}")
    if event.get("observation"):
        lines.append(f"[观察] {event['observation']}")

    img = event.get("img")
    if isinstance(img, str) and img.strip():
        print(f"[GUI] 发送第 {seq} 条事件中的变化截图...")
        send_image_onebot(config, f"base64://{img}")

    if not lines:
        return ""
    return f"--- 进度 {seq} ({event_name}) ---\n" + "\n".join(lines)


def _poll_task_progress(config, user_id, gui_server_url, after=0, timeline=None, state=None):
    """只读取 after 之后的事件；返回新的游标，调用方下次必须继续传该游标。

    state 回传轮询控制信息：seen_running 记录本轮是否观察到 running，
    terminal 标记服务端已到达终态（done=true），调用方据此结束空轮询。
    必须见过 running 才认终态，避免上一轮残留的 success/failed 让本次轮询提前收工。
    """
    import requests

    if not user_id:
        return after
    if state is None:
        state = {}
    try:
        response = requests.get(
            _get_task_progress_url(gui_server_url, user_id),
            params={"after": after}, timeout=10,
        )
        response.raise_for_status()
        progress = response.json()
        for event in progress.get("events", []) or []:
            rendered = _render_progress_event(config, event)
            if rendered and timeline is not None:
                timeline.append(rendered)
        status = str(progress.get("status") or "")
        if status == "running":
            state["seen_running"] = True
        elif progress.get("done") and state.get("seen_running"):
            state["terminal"] = True
        return max(after, int(progress.get("next_seq") or after))
    except requests.exceptions.RequestException as exc:
        # 进度轮询失败不启动新任务，也不中断正在执行的原始 POST 请求。
        print(f"[进度暂时不可用] {exc}")
        return after
    except Exception as exc:
        print(f"[进度解析失败] {exc}")
        return after


def _post_agent_task(config, payload, gui_server_url):
    """
    一个用户指令只启动一个 Agent POST；等待期间增量轮询同一任务的进度。
    返回 (result_holder, timeline)，result_holder 已填充，timeline 为进度文字列表。
    """
    import requests
    import threading

    user_id = str(payload.get("user_id") or "")
    result_holder = {}
    request_done = threading.Event()

    def request_task():
        try:
            response = requests.post(gui_server_url, json=payload)
            response.raise_for_status()
            result_holder["result"] = response.json()
        except requests.exceptions.RequestException as exc:
            message = f"\n[请求失败] (意图: {payload.get('intent')}): {exc}"
            if exc.response is not None:
                message = f"服务器返回: {exc.response.text}"
            result_holder["result"] = message
        finally:
            request_done.set()

    request_thread = threading.Thread(target=request_task, daemon=True)
    request_thread.start()

    timeline = []
    next_seq = 0
    poll_state = {}
    while not poll_state.get("terminal") and not request_done.wait(timeout=GUI_POLL_INTERVAL):
        next_seq = _poll_task_progress(
            config, user_id, gui_server_url,
            after=next_seq, timeline=timeline, state=poll_state,
        )

    # POST 返回前结束事件已经写入 Redis，最后再 drain 一次，防止最后一批事件尚未消费。
    # 已收到终态说明事件流不会再新增，跳过这次补拉。
    if not poll_state.get("terminal"):
        next_seq = _poll_task_progress(
            config, user_id, gui_server_url,
            after=next_seq, timeline=timeline,
        )
    request_thread.join()

    return result_holder.get("result", "未获得任务结果"), timeline


def _summarize_agent_result(config, result, timeline):
    """把服务端 Agent 结果与进度事件整理成给上层模型阅读的文字。"""
    response = "============ GUI 操作结果 ============\n"

    if not isinstance(result, dict):
        response += str(result)
        return response

    # 截图为 base64 大字段，绝不回显到给模型的文字里，只记录长度。
    for key in GUI_SERVER_IMAGE_KEYS:
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            print(f"[GUI] 最终响应包含 {key}（{len(value)} 字符），文字结果中不回显")

    if timeline:
        response += "\n".join(timeline[-12:]) + "\n"

    status = result.get("status")
    if status:
        response += f"**状态**：{status}\n"

    description = result.get("result") or result.get("answer") or result.get("reason")
    response += f"**结果描述**：{description}\n"

    if result.get("reason") and result.get("reason") != description:
        response += f"**原因**：{result.get('reason')}\n"
    response += f"**坐标**：{result.get('coords')}\n"
    response += f"**ReAct轮次**：{result.get('attempts')}\n"

    has_image = any(
        isinstance(result.get(key), str) and result.get(key).strip()
        for key in GUI_SERVER_IMAGE_KEYS
    )
    if has_image:
        # 一次任务只推一张结束图：明确告知上层图片已发出，避免它为描述同一画面再次调用本工具。
        response += (
            "**图片说明**：本次屏幕截图已经直接发送给用户（上文的文字不含图片数据）。"
            "需要向用户说明画面内容时，请直接引用上面的**结果描述**；"
            "不要为了描述同一画面或再取一张图而重复调用本工具，否则用户会收到重复的图片。\n"
        )

    img = result.get("img")
    if isinstance(img, str) and img.strip() and not timeline:
        # 进度事件未提供任何截图时，兜底发送最终截图。
        send_image_onebot(config, f"base64://{img}")
    return response

# 发送图片-onebot
def send_image_onebot(config: RunnableConfig, images_data):
    """
    发送图片到QQ群/QQ/微信
    Args:
        images_data (str): 图片资源数据。支持以下三种模式：
            1. 网络地址: "http://" 或 "https://" 开头的 URL。
            2. 本地路径: 磁盘上的绝对或相对路径 (如 "./test.png")。
            3. 原始数据: 纯 Base64 编码字符串或带 "base64://" 前缀的数据。

    Returns:
        dict: 包含 API 执行结果的字典。
            - 成功: {"status": "ok", "data": {...}, ...}
            - 失败: {"status": "error", "msg": "错误描述"}
    """

    import requests
    import base64
    import os

    if not isinstance(images_data, str) or not images_data.strip():
        return {"status": "error", "msg": f"images_data 必须是非空字符串，实际收到: {type(images_data).__name__}"}

    user_id = str(config["configurable"]["data"]["from_user"]["user_id"])
    user_nick_name = str(config["configurable"]["data"]["from_user"]["user_nick_name"])
    source_id = str(config["configurable"]["data"]["source_id"])
    callback_url = config["configurable"]["data"].get("callback_url", "")
    source_key = config["configurable"]["data"].get("source_key", "napchat")

    # --- 0. 先提取 Base64 数据（供 Web 端和 OneBot 端共用）---
    b64_str = ""
    # 判定是否为网络资源
    if images_data.startswith(("http://", "https://")):
        file_val = images_data
        if source_key == "wxbot":
            try:
                img_resp = requests.get(images_data, timeout=10)
                b64_str = base64.b64encode(img_resp.content).decode('utf-8')
            except Exception as e:
                return {"status": "error", "msg": f"下载图片失败: {str(e)}"}
    # 判定是否为本地文件
    elif os.path.exists(images_data):
        with open(images_data, "rb") as f:
            b64_str = base64.b64encode(f.read()).decode('utf-8')
            file_val = f"base64://{b64_str}"
    # 判定为原始 Base64 数据
    else:
        if images_data.startswith("base64://"):
            file_val = images_data
            b64_str = images_data[9:]
        else:
            file_val = f"base64://{images_data}"
            b64_str = images_data

    # --- Web 端：无 callback_url，返回 data URI 供文本嵌入 ---
    if not callback_url:
        print('[INFO] send_image_onebot: Web 端模式，返回 Base64 图片 data URI')
        return {"status": "web_image", "data_uri": f"data:image/png;base64,{b64_str}"}

    callback_url = str(callback_url)
    base_url = callback_url.rstrip('/')

    # --- OneBot/WxBot 端：通过 HTTP 接口发送图片 ---
    if source_key == "wxbot":
        endpoint = f"{base_url}/api/sendimgmsg"
        payload = {
            "wxid": source_id,
            "image": b64_str
        }
    else:
        target_id = int(source_id)
        sender_id = int(user_id)
        image_cq = f"[CQ:image,file={file_val}]"
        is_private = (target_id == sender_id)

        if is_private:
            endpoint = f"{base_url}/send_private_msg"
            payload = {
                "user_id": target_id,
                "message": image_cq
            }
        else:
            endpoint = f"{base_url}/send_group_msg"
            payload = {
                "group_id": target_id,
                "message": f"@{user_nick_name} \n{image_cq}"
            }

    try:
        response = requests.post(endpoint, json=payload, timeout=10)
        return response.json()
    except Exception as e:
        return {"status": "error", "msg": str(e)}


# 向 GUI Agent 发起请求，通过直接操作电脑桌面的方式来完成目标任务
def gui_trask_invoke(intent:str, config: RunnableConfig, history:dict=None, gui_server_url:str="http://192.168.66.41:8001/api/run_for_agent", gui_client_url:str="http://192.168.66.42:8000/execute", device_type:str="pc"):
    """
    1. 向 GUI Agent 发出指令，让它直接操作电脑桌面来完成目标任务。
    2. 描述当前屏幕界面内容。

    Args:
        intent: (str) 向 GUI 服务器发出的操作指令，如“请打开`我的电脑`。（如果要终止当前GUI任务，请以`/end`作为intent参数的值）
        history: (dict) 当前聊天历史记录，默认可以为 None
        gui_server_url: (str) GUI 服务端，默认为`http://192.168.66.41:8001/api/run_for_agent`
        gui_client_url: (str) GUI 客户端，默认为`http://192.168.66.42:8000/execute`
        device_type: (str) GUI 客户端设备类型（pc/android）默认为`pc`

    Returns:
        操作结果提示(dict)
    Notice：
        - **除非用户明确要求，使用 GUI 操作 PC 屏幕或手机屏幕前，必须征求用户同意，严禁擅自行动**
        - **一次用户请求只调用本工具一次**：需要“截屏并说明”时把要求写进同一个 intent（如“截屏并说明当前屏幕在显示什么”）；每次调用都会向用户推送一张结束图，为描述同一画面重复调用会发出重复图片
        - 凡是对界面的描述，请简单扼要，如实返回子代理和工具返回的内容，**请不要索取更详细描述**
        - GUI Agent 执行时，如果不是补充、更改、修正已发出指令，请提示用户耐心等待返回结果
        - 输入网址时，请告诉 GUI Agent 省略 `http://` 或 `https://`，直接输入域名（如 `www.baidu.com`）
    """
    
    if isinstance(intent, str) and intent.startswith("/gui"):
        return "这是GUI直通命令，请不要执行"
    if not isinstance(intent, str) or not intent.strip():
        return "intent 必须是非空的 GUI 操作指令文本"
    user_id = str(config["configurable"]["data"]["from_user"]["user_id"])
    history = str(config["configurable"]["history"]["data"]["event_tuple"])

    print(f"[GUI] history 长度: {len(history)}")
    
    # 构造请求数据，匹配 gui_server.py 中的 AgentRequest 模型
    payload = {
        "user_id": user_id,
        "intent": intent,
        "history": history,
        "max_attempts": 3,
        "gui_client_url": gui_client_url,
        "show_img": True,
        "device_type": device_type
    }
    
    print(f"\n[线程启动] 正在向 {gui_server_url} 发送请求: {intent}")

    # 一个用户指令只启动一个 Agent POST；等待期间增量轮询同一任务的进度。
    result, timeline = _post_agent_task(config, payload, gui_server_url)
    response = _summarize_agent_result(config, result, timeline)

    print(response)

    return response

# 向 GUI Agent 发起请求，通过直接操作手机屏幕的方式来完成目标任务
def gui_trask_invoke_android(intent:str, config: RunnableConfig, history:dict=None, gui_server_url:str="http://192.168.66.41:8001/api/run_for_agent", gui_client_url:str="http://192.168.66.40:8000/execute", device_type:str="android"):
    """
    1. 向 GUI Agent 发出指令，让它直接操作**手机屏幕**来完成目标任务。
    2. 描述当前屏幕界面内容。

    Args:
        intent: (str) 向 GUI 服务器发出的操作指令，如“请回到`主屏幕`”。（如果要终止当前GUI任务，请以`/end`作为intent参数的值）
        history: (dict) 当前聊天历史记录，默认可以为 None
        gui_server_url: (str) GUI 服务端，默认为`http://192.168.66.41:8001/api/run_for_agent`
        gui_client_url: (str) GUI 客户端，默认为`http://192.168.66.40:8000/execute`
        device_type: (str) GUI 客户端设备类型（pc/android）默认为`android`

    Returns:
        操作结果提示(dict)
    Notice：
        - **一次用户请求只调用本工具一次**：需要“截屏并说明”时把要求写进同一个 intent（如“截屏并说明手机屏幕在显示什么”）；每次调用都会向用户推送一张结束图，为描述同一画面重复调用会发出重复图片
        - 凡是对界面的描述，请简单扼要，如实返回子代理和工具返回的内容，**请不要索取更详细描述**
        - GUI Agent 执行时，如果不是补充、更改、修正已发出指令，请提示用户耐心等待返回结果
        - 输入网址时，请告诉 GUI Agent 省略 `http://` 或 `https://`，直接输入域名（如 `www.baidu.com`）
    """
    
    if isinstance(intent, str) and intent.startswith("/gui"):
        return "这是GUI直通命令，请不要执行"
    if not isinstance(intent, str) or not intent.strip():
        return "intent 必须是非空的 GUI 操作指令文本"

    user_id = str(config["configurable"]["data"]["from_user"]["user_id"])
    history = str(config["configurable"]["history"]["data"]["event_tuple"])

    print(f"[GUI] history 长度: {len(history)}")
    
    # 构造请求数据，匹配 gui_server.py 中的 AgentRequest 模型
    payload = {
        "user_id": user_id,
        "intent": intent,
        "history": history,
        "max_attempts": 3,
        "gui_client_url": gui_client_url,
        "show_img": True,
        "device_type": device_type
    }
    
    print(f"\n[线程启动] 正在向 {gui_server_url} 发送请求: {intent}")

    # 一个用户指令只启动一个 Agent POST；等待期间增量轮询同一任务的进度。
    result, timeline = _post_agent_task(config, payload, gui_server_url)
    response = _summarize_agent_result(config, result, timeline)

    print(response)

    return response

# 向 GUI Server 发起手动流程自动化请求，按预定义的步骤列表顺次执行桌面操作
def gui_trask_flow(
    config: RunnableConfig, 
    flow_data,
    params: dict = None,
    gui_server_url: str = DEFAULT_GUI_FLOW_URL,
    gui_client_url: str = DEFAULT_GUI_CLIENT_URL_PC,
    time_sleep: float = 3.0
):

    """
    向 GUI Agent 发起手动流程自动化请求，按预定义的步骤列表顺次执行桌面操作。
    
    Args:
        flow_data: (list or str) 操作步骤列表（list），或 JSON 文本（str），或 JSON 文件的路径字符串（str）
        params: (dict, optional) 动态参数字典，默认 None
        gui_server_url: (str) GUI 服务端，默认为`http://192.168.66.41:8001/api/execute_manual_flow`
        gui_client_url: (str) GUI 客户端，默认为`http://192.168.66.42:8000/execute`
        time_sleep: (float) 每一步执行后的等待秒数，默认 3.0
    Returns:
        dict: 服务器返回的执行结果
    Notice
        - **必须在用户提供明确的参数时使用**
        - 除非用户明确要求，否则无须手动替换占位符变量，请直接提交
        - 参数格式：
        ```json
            [
                {
                    "auto": {
                        "action": "double_click",
                        "coords": [
                            41,
                            448
                        ],
                        "text": "",
                        "key": ""
                    },
                    "description": "打开chrome",
                    "time_sleep": 3.0
                },
                {
                    "auto": {
                        "action": "click",
                        "coords": [
                            338,
                            63
                        ],
                        "text": "",
                        "key": ""
                    },
                    "description": "点击浏览器地址栏",
                    "time_sleep": 3.0
                }
            ]
        ```
    """
    # flow_data 兼容三种输入：list 直接使用；str 且是存在的文件路径 -> 读文件；其余 str -> 当作 JSON 文本解析。
    import json
    import os
    import requests

    if isinstance(flow_data, str):
        text = flow_data.strip()
        if not text:
            return {"status": "failed", "reason": "flow_data 为空字符串，无法执行流程"}
        if os.path.exists(text):
            try:
                with open(text, "r", encoding="utf-8") as f:
                    flow_data = json.load(f)
            except Exception as e:
                return {"status": "failed", "reason": f"读取或解析流程 JSON 文件失败: {e}"}
        else:
            try:
                flow_data = json.loads(text)
            except Exception as e:
                return {"status": "failed", "reason": f"flow_data 不是合法 JSON，也不是存在的文件路径: {e}"}

    if isinstance(flow_data, dict):
        flow_data = [flow_data]

    if not isinstance(flow_data, list) or not flow_data:
        return {"status": "failed", "reason": "flow_data 必须是非空的操作步骤列表"}

    # params 兼容：模型有时会把参数字典序列化成 JSON 文本传入。
    if isinstance(params, str):
        try:
            params = json.loads(params) if params.strip() else None
        except Exception:
            return {"status": "failed", "reason": "params 必须是字典，传入的字符串无法解析为 JSON"}
    if params is not None and not isinstance(params, dict):
        return {"status": "failed", "reason": "params 必须是字典或 None"}

    payload = {
        "flow_data": flow_data,
        "endpoint": gui_client_url,
        "time_sleep": time_sleep,
        "params": params
    }
    
    print(f"\n[线程启动] 正在向 {gui_server_url} 发送手动流程自动化请求")
    
    try:
        result = requests.post(gui_server_url, json=payload)
        result.raise_for_status()
        result = result.json()
    except requests.exceptions.RequestException as e:
        result = f"\n[请求失败]: {e}"
        if hasattr(e, 'response') and e.response is not None:
            result = f"服务器返回: {e.response.text}"
        print(result)
        return result

    response = "============ GUI 流程自动化操作结果 ============\n"

    screenshot = result.get("screenshot") if isinstance(result, dict) else None
    if isinstance(screenshot, str) and screenshot.strip():
        print('[GUI] 发送图片到聊天界面...')
        img_result = send_image_onebot(config, f"base64://{screenshot}")
        # Web 端：将图片以 Markdown 格式嵌入文本回复
        if isinstance(img_result, dict) and img_result.get("status") == "web_image":
            response += f'\n![截图]({img_result["data_uri"]})\n'

    if isinstance(result, dict):
        status = result.get("status")
        if status:
            response += f'**状态**：{status}\n'
        # 成功时返回 message，失败时返回 reason，二者不可混用。
        description = result.get("message") or result.get("reason") or result.get("description")
        response += f'**结果描述**：{description}\n'
        if result.get("error_step") is not None:
            response += f'**失败步骤**：第 {result.get("error_step")} 步\n'
        if result.get("total_steps") is not None:
            response += f'**步骤数**：{result.get("total_steps")}\n'
    else:
        response += f"{result}\n"

    print(response)

    return response


# 终止当前GUI任务
def gui_trask_end(config: RunnableConfig, gui_client_url:str = DEFAULT_GUI_CLIENT_URL_PC, history:dict=None, gui_server_url:str=DEFAULT_GUI_SERVER_URL, device_type:str="pc"):
    """
    终止当前正在进行的 GUI Agent 对PC桌面的操作 或者 停止对手机屏幕的操作

    Args:
        history: (dict) 当前聊天历史记录，默认可以为 None
        gui_server_url: (str) GUI 服务端，默认为`http://192.168.66.41:8001/api/run_for_agent`
        gui_client_url: (str) GUI 客户端，如果操作PC，为`http://192.168.66.42:8000/execute`，如果是操作手机屏幕，则为`http://192.168.66.40:8000/execute`
        device_type: (str) GUI 客户端设备类型（pc/android）默认为`pc`
    Returns:
        操作结果提示(dict)
    Notice:
        **注意不是停止系统进程，是停止当前正在进行的 GUI Agent 任务**
    """
    
    user_id = str(config["configurable"]["data"]["from_user"]["user_id"])
    history = str(config["configurable"]["history"]["data"]["event_tuple"])

    print(f"[GUI] history 长度: {len(history)}")
    
    intent = '/end'

    # 构造请求数据，匹配 gui_server.py 中的 AgentRequest 模型
    payload = {
        "user_id": user_id,
        "intent": intent,
        "history": history,
        "max_attempts": 3,
        "gui_client_url": gui_client_url,
        "show_img": True,
        "device_type": device_type
    }
    
    print(f"\n[线程启动] 正在向 {gui_server_url} 发送请求: {intent}")

    # /end 分支在服务端直接结束并清理任务状态，不产生进度事件，这里仍复用同一套等待逻辑。
    result, timeline = _post_agent_task(config, payload, gui_server_url)
    response = _summarize_agent_result(config, result, timeline)

    print(response)

    return response

