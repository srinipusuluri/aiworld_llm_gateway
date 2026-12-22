"""OpenAI Python SDK pointed at the gateway. pip install openai"""
import os
from openai import OpenAI

client = OpenAI(
    base_url=os.environ["GATEWAY_URL"].rstrip("/") + "/v1",
    api_key=os.environ["GATEWAY_API_KEY"],  # sk-gw-...
)

resp = client.chat.completions.create(
    model=os.environ.get("GATEWAY_MODEL", "fast"),
    messages=[{"role": "user", "content": "Say hello in five words."}],
    extra_body={"gateway": {"pii_mode": "redact", "tags": {"app": "demo"}}},
)
print(resp.choices[0].message.content)
print("gateway meta:", getattr(resp, "gateway", None) or resp.model_extra.get("gateway"))

for chunk in client.chat.completions.create(
    model=os.environ.get("GATEWAY_MODEL", "fast"),
    messages=[{"role": "user", "content": "Count to 5."}],
    stream=True,
):
    if chunk.choices and chunk.choices[0].delta.content:
        print(chunk.choices[0].delta.content, end="", flush=True)
print()
