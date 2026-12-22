"""G5 analytics: reconciliation (UC64), showback (UC65), trends/forecast (UC66), Prometheus
metrics (UC67) and alert rules (UC68). Pure logic lives here; HTTP in routers/{analytics,
metrics,alerts}.py; storage in storage/sql/analytics_store.py."""
