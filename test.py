# from langchain_openai import ChatOpenAI

# # llm = ChatOpenAI(
# #     model="google/gemini-3.1-pro-preview",
# #     api_key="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",
# #     base_url="http://59.152.124.221:8033/api/v1" # 他妈的，virmach会偷偷给你的VPS换IP，要注意
# # )




# llm = ChatOpenAI(
#     model="google/gemini-3.1-pro-preview",
#     api_key="YOUR_API_KEY",
#     base_url="http://59.152.124.221:8033/api/v1",
#     default_headers={"Authorization": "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"} # Adjust if the service requires custom headers
# )


# response = llm.invoke("你好，请用中文介绍一下你自己，你是谁创造的？")
# print(response.content)



from langchain_openai import ChatOpenAI

# Replace YOUR_ACTUAL_API_KEY with your key
api_key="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"

llm = ChatOpenAI(
    model="google/gemini-3.1-pro-preview",
    api_key=api_key,
    base_url="http://59.152.124.221:8033/api/v1",
    default_headers={
        "Authorization": f"Bearer {api_key}"
    }
)

response = llm.invoke("你好，请用中文介绍一下你自己，你是谁创造的？")
print(response.content)