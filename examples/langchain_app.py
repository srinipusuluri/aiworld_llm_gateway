"""LangChain via the gateway. pip install langchain-openai"""
import os
from langchain_openai import ChatOpenAI

llm = ChatOpenAI(
    base_url=os.environ["GATEWAY_URL"].rstrip("/") + "/v1",
    api_key=os.environ["GATEWAY_API_KEY"],
    model=os.environ.get("GATEWAY_MODEL", "fast"),
    temperature=0,
    extra_body={"gateway": {"pii_mode": "redact"}},
)
print(llm.invoke("Summarize what an LLM gateway does in one sentence.").content)
