# Queue (stub, not implemented)

The gateway is synchronous: every write (usage, audit) is awaited in-request, and there are no
background tasks (required for Vercel). A future async path could add:

- a queue (SQS, Redis Streams, or Upstash QStash) for usage/audit event ingestion
- a worker process consuming it and batching writes to Postgres
- async batch/long-running completions with a polling endpoint

Nothing here is wired up. Contributions should keep the in-request path as the default.
