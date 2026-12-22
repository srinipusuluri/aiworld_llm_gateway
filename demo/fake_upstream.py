#!/usr/bin/env python
"""Local fake upstream for the UC55-57 demo (stdlib only; never contacts the internet).

Serves, on one port: OpenAI-compatible chat/embeddings, Azure OpenAI deployment routes,
a HashiCorp Vault KV v2 read and AWS Secrets Manager GetSecretValue. Replies never echo a
whole key: only its last 4 characters, which is how the scenarios tell which key (platform
vs tenant BYOK) the gateway presented.

  python demo/fake_upstream.py --port 9911
"""
from __future__ import annotations

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VAULT_TOKEN = "vault-demo-token"
VAULT_VALUE = "vault-secret-value-9876"
AWSSM_JSON = {"api_key": "awssm-secret-value-5432", "other": "x"}


def _tail(k: str | None) -> str:
    return (k or "none")[-4:]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, obj, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw)
        except ValueError:
            return {}

    def _chat(self, text, stream):
        if not stream:
            return self._send(200, {"model": "fake", "choices": [
                {"index": 0, "message": {"role": "assistant", "content": text},
                 "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}})
        parts = text.split(" ")
        chunks = [{"choices": [{"index": 0, "delta": {"content": p + " "}}]} for p in parts]
        chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        chunks.append({"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 7,
                                                 "total_tokens": 12}})
        out = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        self._send(200, out.encode(), "text/event-stream")

    def do_GET(self):
        m = re.match(r"^/v1/secret/data/(.+)$", self.path.split("?")[0])
        if m:
            if self.headers.get("x-vault-token") != VAULT_TOKEN:
                return self._send(403, {"errors": ["permission denied"]})
            if m.group(1) != "demo/openai":
                return self._send(404, {"errors": []})
            return self._send(200, {"data": {"data": {"api_key": VAULT_VALUE}}})
        self._send(200, {"ok": True})

    def do_POST(self):
        path, _, query = self.path.partition("?")
        body = self._body()
        if self.headers.get("x-amz-target") == "secretsmanager.GetSecretValue":
            if not (self.headers.get("authorization") or "").startswith("AWS4-HMAC-SHA256"):
                return self._send(403, {})
            if body.get("SecretId") != "demo/openai":
                return self._send(400, {"__type": "ResourceNotFoundException"})
            return self._send(200, {"SecretString": json.dumps(AWSSM_JSON)})
        az = re.match(r"^/openai/deployments/([^/]+)/(chat/completions|embeddings)$", path)
        if az:
            key = self.headers.get("api-key")
            if not key:
                return self._send(401, {"error": {"message": "missing api-key"}})
            ver = re.search(r"api-version=([^&]+)", query)
            if az.group(2) == "embeddings":
                return self._send(200, {"data": [{"index": i, "embedding": [0.1, 0.2, 0.3]}
                                                 for i, _ in enumerate(body.get("input", []))],
                                        "usage": {"prompt_tokens": 4}})
            return self._chat(f"azure deployment={az.group(1)} api-version="
                              f"{ver.group(1) if ver else '?'} served-by-key-ending-{_tail(key)}",
                              body.get("stream"))
        if path in ("/v1/chat/completions", "/v1/embeddings"):
            auth = self.headers.get("authorization") or ""
            if not auth.startswith("Bearer "):
                return self._send(401, {"error": {"message": "no key"}})
            if path.endswith("embeddings"):
                return self._send(200, {"data": [{"index": i, "embedding": [0.1, 0.2]}
                                                 for i, _ in enumerate(body.get("input", []))],
                                        "usage": {"prompt_tokens": 3}})
            return self._chat(f"openai-compat served-by-key-ending-{_tail(auth[7:])}",
                              body.get("stream"))
        self._send(404, {"error": {"message": "not found"}})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9911)
    a = ap.parse_args()
    print(f"fake upstream on 127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
