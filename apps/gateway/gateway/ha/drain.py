"""Graceful shutdown: flip /ready to 503 as soon as SIGTERM arrives.

uvicorn installs its own SIGTERM handler before the lifespan starts; we chain to it, so
uvicorn still stops accepting new connections and lets in-flight requests finish (bounded by
--timeout-graceful-shutdown). During that window keep-alive connections that poll /ready see
503 "draining". Load balancers should additionally be given a preStop delay (see infra/k8s).
"""
from __future__ import annotations

import logging
import signal
import threading

log = logging.getLogger("gateway.ha")


def install_drain_handler(app) -> bool:
    if threading.current_thread() is not threading.main_thread():
        return False
    try:
        previous = signal.getsignal(signal.SIGTERM)

        def handler(signum, frame):
            app.state.draining = True
            log.info("SIGTERM received: draining (readiness now 503)")
            if callable(previous):
                previous(signum, frame)
            elif previous == signal.SIG_DFL:
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                signal.raise_signal(signal.SIGTERM)

        signal.signal(signal.SIGTERM, handler)
        return True
    except (ValueError, OSError):
        return False
