"""Vercel serverless entrypoint (Python runtime, ASGI).

Vercel looks for a module-level ``app``. ``gateway.main.app`` is resolved lazily
(module ``__getattr__``): importing it builds the FastAPI object only; NO database or
network work happens at import time. Storage/KV are initialised in the lifespan or on
the first request.

Vercel pitfalls (see docs/deployment-vercel.md):
  * No DATABASE_URL on Vercel => ephemeral sqlite in /tmp (demo mode, lost on cold start,
    not shared between instances). Use Neon Postgres for anything real.
  * No background tasks after the response is sent: all writes are awaited in-request.
  * Without Upstash, rate limits / cache / circuit breakers are per-instance (MemoryKV)
    approximations.
  * Streaming can be unreliable behind some proxies: set STREAMING_MODE=buffered.
  * Hard function limit is 60s (maxDuration); REQUEST_DEADLINE_S=50 stays below it.
"""
from gateway.main import app  # noqa: F401
