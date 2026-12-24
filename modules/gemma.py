"""LiteRT-LM engine lifecycle and serialized generation."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from litert_lm import (
    Backend,
    ConstrainedDecodingConfig,
    Engine,
    LiteRtLmConstraintProviderType,
    ModelInfo,
    ResponseFormat,
    SpeculativeDecodingConfig,
    SpeculativeDecodingMode,
    ThinkingConfig,
)

from modules import prompts


class GemmaError(RuntimeError):
    pass


@dataclass(frozen=True)
class Generation:
    text: str
    output_tokens: int
    truncated: bool


def _response_text(response: Any) -> str:
    text = getattr(response, "text", None)
    if callable(text):
        text = text()
    if isinstance(text, str) and text.strip():
        return text.strip()
    contents = getattr(response, "contents", None)
    if contents is not None:
        rendered = str(contents).strip()
        if rendered:
            return rendered
    return str(response).strip()


class GemmaEngine:
    def __init__(
        self,
        model_path: Path | str,
        context_tokens: int = 4096,
        output_tokens: int = 320,
    ):
        self.model_path = Path(model_path)
        self.context_tokens = int(context_tokens)
        self.output_tokens = int(output_tokens)
        self._lock = threading.RLock()
        self._closed = False
        self.engine = Engine(
            model_path=str(self.model_path),
            backend=Backend.CPU(),
            enable_benchmark=True,
            speculative_decoding_config=SpeculativeDecodingConfig(
                mode=SpeculativeDecodingMode.OFF
            ),
        )
        self.model_max_context = self.context_tokens
        self.supports_thinking = False
        try:
            with ModelInfo(str(self.model_path)) as info:
                self.model_max_context = int(
                    info.max_context_tokens or self.context_tokens
                )
                llm = info.llm
                self.supports_thinking = (
                    bool(llm.supports_thinking()) if llm else False
                )
        except Exception:
            pass
        if self.context_tokens > self.model_max_context:
            raise GemmaError(
                f"Kontextlimit {self.context_tokens} überschreitet das "
                f"Modelllimit {self.model_max_context}."
            )

    def new_conversation(
        self,
        messages: list[dict[str, str]] | None = None,
        *,
        system_prompt: str = prompts.CHAT_SYSTEM_PROMPT,
        max_output_tokens: int | None = None,
        constrained_json: bool = False,
    ):
        with self._lock:
            constrained = (
                ConstrainedDecodingConfig(
                    enable=True,
                    provider=LiteRtLmConstraintProviderType.LL_GUIDANCE,
                )
                if constrained_json
                else None
            )
            return self.engine.create_conversation(
                messages=messages or [],
                system_message=system_prompt,
                automatic_tool_calling=False,
                thinking_config=ThinkingConfig(enable_thinking=False),
                constrained_decoding_config=constrained,
                max_output_tokens=max_output_tokens or self.output_tokens,
                speculative_decoding_config=SpeculativeDecodingConfig(
                    mode=SpeculativeDecodingMode.OFF
                ),
            )

    def prompt_tokens(self, conversation: Any, text: str) -> int:
        with self._lock:
            rendered = conversation.render_message_to_string(text)
            return len(self.engine.tokenize(rendered))

    def close_conversation(self, conversation: Any) -> None:
        with self._lock:
            close = getattr(conversation, "close", None)
            if callable(close):
                close()

    def send(
        self,
        conversation: Any,
        text: str,
        *,
        max_output_tokens: int | None = None,
        response_schema: dict | None = None,
    ) -> Generation:
        limit = max_output_tokens or self.output_tokens
        response_format = (
            ResponseFormat.json(response_schema) if response_schema else None
        )
        with self._lock:
            if self._closed:
                raise GemmaError("Engine ist geschlossen.")
            response = conversation.send_message(
                text,
                thinking_config=ThinkingConfig(enable_thinking=False),
                max_output_tokens=limit,
                response_format=response_format,
            )
        output_tokens = 0
        try:
            info = conversation.get_benchmark_info()
            output_tokens = int(info.last_decode_token_count)
        except Exception:
            pass
        answer = _response_text(response)
        if not answer:
            raise GemmaError("Die Engine lieferte keine Antwort.")
        return Generation(
            text=answer,
            output_tokens=output_tokens,
            truncated=output_tokens >= limit,
        )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            close = getattr(self.engine, "close", None)
            if callable(close):
                close()
