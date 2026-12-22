"""Capability and context-window validation."""
from __future__ import annotations

from gateway.contracts.chat import ChatCompletionRequest
from gateway.contracts.errors import GatewayError
from gateway.contracts.registry import ModelConfig


def validate_capabilities(req: ChatCompletionRequest, model: ModelConfig) -> None:
    cap = model.capabilities

    def fail(what: str) -> GatewayError:
        return GatewayError(
            "capability_not_supported", f"Model '{model.alias}' does not support {what}"
        )

    if cap.embeddings and not cap.text:
        raise fail("chat completions (embedding-only model; use /v1/embeddings)")
    if req.tools and not cap.tools:
        raise fail("tools")
    for m in req.messages:
        if isinstance(m.content, list):
            for p in m.content:
                if p.type == "image_url" and not cap.vision:
                    raise fail("image input (vision)")
                if p.type == "input_audio" and not cap.audio:
                    raise fail("audio input")
    rf = (req.response_format or {}).get("type")
    if rf in ("json_object", "json_schema") and not cap.json_mode:
        raise fail("JSON mode")
    if req.stream and not cap.streaming:
        raise fail("streaming")


def validate_context(est_input: int, max_out: int | None, model: ModelConfig) -> None:
    need = est_input + (max_out or 0)
    if need > model.context_window:
        raise GatewayError(
            "context_length_exceeded",
            f"Requested ~{need} tokens (input {est_input} + max output {max_out or 0}) exceeds "
            f"context window of {model.context_window} for '{model.alias}'",
        )
