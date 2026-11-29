import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import List, Dict, Any, Union, Optional
import json
import os
from dotenv import load_dotenv
from contextlib import asynccontextmanager

load_dotenv()

# 导入需要封装的函数
from gui_tools import execute_manual_flow, run_for_agent
from gui_redis import redis_manager

@asynccontextmanager
async def lifespan(app: FastAPI):
    print("正在清理 Redis 中的所有任务状态...")
    redis_manager.clear_all_tasks()
    print("清理完成。")
    yield
    # 这里可以添加关闭时的清理逻辑

app = FastAPI(
    title="GUI Agent Server", 
    description="提供 GUI 自动化操作的 API 接口",
    lifespan=lifespan
)

# 定义请求体模型
class ManualFlowRequest(BaseModel):
    flow_data: Union[List[Dict[str, Any]], str]
    endpoint: str = os.getenv("GUI_CLIENT_URL")
    time_sleep: float = 3.0
    params: Optional[Dict[str, Any]] = None

class AgentRequest(BaseModel):
    user_id: str
    intent: str
    device_type: str = "pc"  # 新增设备类型，默认为 pc
    max_attempts: int = 5
    gui_client_url: Optional[str] = None  # 改为可选，由路由逻辑决定
    show_img: bool = True
    history: Union[List[Dict], str] = None


def normalize_history(history):
    """
    归一化 history，兼容 list/dict 以及被字符串化后的 JSON/Python 字面量。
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
            # 处理双重编码字符串（例如 "\"[{...}]\""）
            if isinstance(parsed, str):
                try:
                    parsed2 = json.loads(parsed)
                    return parsed2
                except Exception:
                    return parsed
            return parsed
        except Exception:
            pass

        # 第 2 轮：Python 字面量（例如 "[{'a': 1}]")
        try:
            import ast
            parsed = ast.literal_eval(text)
            return parsed
        except Exception:
            pass

    # 兜底：保持原值，避免抛错影响主流程
    return history

@app.post("/api/execute_manual_flow")
def api_execute_manual_flow(req: ManualFlowRequest):
    """
    顺次执行手动定义的流程自动化列表。
    """
    try:
        result = execute_manual_flow(
            flow_data=req.flow_data,
            endpoint=req.endpoint,
            time_sleep=req.time_sleep,
            params=req.params
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/run_for_agent")
def api_run_for_agent(req: AgentRequest):
    """
    执行 GUI Agent 任务，根据自然语言意图自动操作桌面。
    """
    normalized_history = normalize_history(req.history)
    history_type = type(normalized_history).__name__
    history_items = len(normalized_history) if isinstance(normalized_history, list) else "-"
    print(f"AgentRequest: user_id={req.user_id}, device_type={req.device_type}, history_type={history_type}, history_items={history_items}")

    # 智能路由逻辑
    target_url = req.gui_client_url
    if not target_url:
        if req.device_type.lower() == "android":
            target_url = os.getenv("GUI_CLIENT_URL_ANDROID")
        else:
            target_url = os.getenv("GUI_CLIENT_URL")
            
    if not target_url:
        raise HTTPException(status_code=500, detail=f"未配置 {req.device_type} 的客户端 URL，请检查 .env 文件")

    try:
        result = run_for_agent(
            user_id=req.user_id,
            intent=req.intent,
            max_attempts=req.max_attempts,
            gui_client_url=target_url,
            show_img=req.show_img,
            history=normalized_history,
            device_type=req.device_type
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/task_progress/{user_id}")
def api_task_progress(user_id: str, after: int = 0):
    """按 seq 增量读取任务进度；相同画面的中间事件不携带图片。"""
    try:
        after = max(0, after)
        events = redis_manager.get_task_progress(user_id, after=after)
        status = redis_manager.get_task_status(user_id) or "unknown"
        return {
            "session_id": user_id,
            "status": status,
            "events": events,
            "next_seq": redis_manager.get_progress_seq(user_id),
            "done": status in {"success", "failed", "interrupted", "waiting_for_human"},
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    print("启动 GUI Agent Server...")
    uvicorn.run(app, host="0.0.0.0", port=8001)
