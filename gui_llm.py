from openai import OpenAI
import os
from dotenv import load_dotenv

load_dotenv()


class LLMWrapper:
    """OpenAI 客户端封装，提供与 langchain ChatOpenAI 兼容的 invoke 接口"""

    def __init__(self):
        self.client = OpenAI(
            api_key="not-needed",  # 代理不校验 key
            base_url=os.getenv("LLM_BASE_URL", "http://192.168.66.43:9382/llm/v1"),
        )
        self.model = os.getenv("LLM_MODEL", "gpt-3.5-turbo")

    def invoke(self, messages):
        """兼容 langchain 的 invoke 接口，支持字符串和 LangChain 消息对象"""
        # 转换消息格式为 OpenAI 格式
        converted = []
        if isinstance(messages, str):
            converted = [{"role": "user", "content": messages}]
        else:
            for m in messages:
                if hasattr(m, 'type') and hasattr(m, 'content'):
                    # LangChain 消息对象 (SystemMessage, HumanMessage 等)
                    role = "assistant" if m.type == "ai" else ("system" if m.type == "system" else "user")
                    converted.append({"role": role, "content": m.content})
                elif isinstance(m, dict):
                    converted.append(m)
                else:
                    converted.append({"role": "user", "content": str(m)})

        response = self.client.chat.completions.create(
            model=self.model,
            messages=converted,
        )
        return response.choices[0].message


llm = LLMWrapper()

if __name__ == "__main__":
    response = llm.invoke("1+2=？")
    print(response.content)
