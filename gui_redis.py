import redis
import json
import os
from dotenv import load_dotenv

load_dotenv()

class RedisContextManager:
    def __init__(self, host=None, port=None, db=None):
        self.host = host or os.getenv("REDIS_HOST", "127.0.0.1")
        self.port = port or int(os.getenv("REDIS_PORT", 6379))
        self.db = db or int(os.getenv("REDIS_DB", 13))
        self.redis_client = redis.Redis(host=self.host, port=self.port, db=self.db, decode_responses=True)
        
    def set_task_status(self, session_id, status):
        self.redis_client.set(f"task:{session_id}:status", status)
        
    def get_task_status(self, session_id):
        return self.redis_client.get(f"task:{session_id}:status")
        
    def add_history(self, session_id, thought, action, observation):
        record = {
            "T": thought,
            "A": action,
            "O": observation
        }
        self.redis_client.rpush(f"task:{session_id}:history", json.dumps(record, ensure_ascii=False))
        
    def get_history(self, session_id):
        records = self.redis_client.lrange(f"task:{session_id}:history", 0, -1)
        return [json.loads(r) for r in records]
        
    def set_summary(self, session_id, summary):
        self.redis_client.set(f"task:{session_id}:summary", summary)
        
    def get_summary(self, session_id):
        return self.redis_client.get(f"task:{session_id}:summary")
        
    def set_task_intent(self, session_id, intent):
        self.redis_client.set(f"task:{session_id}:current_intent", intent)
        
    def get_task_intent(self, session_id):
        return self.redis_client.get(f"task:{session_id}:current_intent")

    # --- 任务前后截图与增量进度 ---
    def reset_task_progress(self, session_id):
        self.redis_client.delete(
            f"task:{session_id}:progress",
            f"task:{session_id}:progress_seq",
            f"task:{session_id}:before_img",
        )

    def set_before_screenshot(self, session_id, screenshot):
        if screenshot:
            self.redis_client.set(f"task:{session_id}:before_img", screenshot)

    def get_before_screenshot(self, session_id):
        return self.redis_client.get(f"task:{session_id}:before_img")

    def get_progress_seq(self, session_id):
        value = self.redis_client.get(f"task:{session_id}:progress_seq")
        return int(value or 0)

    def add_progress(self, session_id, event, thought="", action=None,
                     observation="", image_changed=False, image=None,
                     change_ratio=None, action_count=0):
        """写入一条增量事件；只有画面变化时才由调用方传入图片。"""
        seq = self.redis_client.incr(f"task:{session_id}:progress_seq")
        record = {
            "seq": seq,
            "event": event,
            "thought": thought or "",
            "action": action or {},
            "observation": observation or "",
            "image_changed": bool(image_changed),
            "action_count": action_count,
        }
        if change_ratio is not None:
            record["change_ratio"] = round(float(change_ratio), 6)
        if image:
            record["img"] = image
        self.redis_client.rpush(
            f"task:{session_id}:progress",
            json.dumps(record, ensure_ascii=False),
        )
        return record

    def get_task_progress(self, session_id, after=0):
        """seq 从 1 连续自增并按序 rpush，列表下标与 seq-1 一一对应，
        直接从 after 下标开始切片，避免每次轮询都反序列化历史事件（含 base64 图片）。"""
        start = max(0, int(after))
        records = self.redis_client.lrange(f"task:{session_id}:progress", start, -1)
        events = [json.loads(record) for record in records]
        return [event for event in events if event.get("seq", 0) > start]

    def get_last_progress_screenshot(self, session_id):
        """人在回路或任务接管后，找到此前最后一张已发送图片，避免结束事件重复发图。"""
        records = self.redis_client.lrange(f"task:{session_id}:progress", 0, -1)
        for record in reversed(records):
            event = json.loads(record)
            if event.get("img"):
                return event["img"]
        return None

    # --- 全局占用锁机制 ---
    def set_global_active_user(self, session_id):
        """设置当前占用 Agent 的用户"""
        self.redis_client.set("global:active_user", session_id)
        
    def get_global_active_user(self):
        """获取当前占用 Agent 的用户"""
        return self.redis_client.get("global:active_user")
        
    def clear_global_active_user(self, session_id):
        """
        清除全局占用锁。
        为了安全，只有当前占用者（或强制清理时）才能清除。
        """
        current_user = self.get_global_active_user()
        if current_user == session_id or current_user is None:
            self.redis_client.delete("global:active_user")
            return True
        return False

    def clear_all_tasks(self):
        """
        清空所有任务相关的键以及全局占用锁。
        """
        keys = self.redis_client.keys("task:*")
        if keys:
            self.redis_client.delete(*keys)
        self.redis_client.delete("global:active_user")

redis_manager = RedisContextManager()
