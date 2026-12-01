from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Protocol, cast

from .config import settings
from .llm import get_model, kv_prefix_reused, kv_resident_tokens

if TYPE_CHECKING:
    # Types only — keeps the runtime `anthropic` import lazy (see ClaudeProvider).
    from anthropic.types import (
        CacheControlEphemeralParam,
        Message,
        MessageParam,
        TextBlockParam,
    )
    from llama_cpp.llama_types import (
        ChatCompletionRequestMessage,
        ChatCompletionRequestSystemMessage,
        ChatCompletionRequestUserMessage,
        CreateChatCompletionResponse,
    )

# Marks the stable end of the prompt prefix. Render order is tools -> system ->
# messages, so this caches everything ahead of the volatile per-run user
# payload. Dormant until the prefix clears the model's minimum cacheable
# length (4096 tokens on Haiku 4.5) — the API reports zeros rather than
# erroring, which is what makes the token counters below worth recording.
# Annotated so the system block below type-checks as a TextBlockParam: a dict
# read from a variable is inferred as dict[str, str] and never re-matched
# against the TypedDict, unlike an inline literal.
CACHE_CONTROL: CacheControlEphemeralParam = {"type": "ephemeral"}


@dataclass(frozen=True, slots=True)
class GenResult:
    text: str
    provider: str          # "local" | "claude"
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    # Input tokens served from cache. Claude: cache_read_input_tokens, which is
    # *excluded* from input_tokens — the full prompt is the sum of the three.
    # Local: prompt tokens skipped via KV prefix reuse.
    cache_read_tokens: int | None = None
    # Input tokens written to cache at a price premium. Claude-only; the local
    # KV cache is a side effect of generating, so there is nothing to charge.
    cache_write_tokens: int | None = None


def prompt_token_split(result: GenResult) -> tuple[int, int]:
    """(cached, uncached) prompt tokens, normalised across the two providers.

    The two count differently and the difference is easy to get backwards:
    Claude *excludes* cache reads from `input_tokens`, while llama.cpp's
    `prompt_tokens` is the whole prompt including the reused prefix.
    """
    cached = result.cache_read_tokens or 0
    reported = result.input_tokens or 0
    uncached = reported if result.provider == "claude" else max(reported - cached, 0)
    return cached, uncached


class Provider(Protocol):
    name: str
    model: str

    async def generate(self, system: str, user: str, max_tokens: int) -> GenResult: ...


class LocalProvider:
    name = "local"

    def __init__(self) -> None:
        # Path().name rather than os.path.basename: the latter is typed with a
        # constrained TypeVar, so it widens to str | bytes here.
        self.model = Path(settings.model_path).name

    @staticmethod
    def _call(
        system: str, user: str, max_tokens: int
    ) -> tuple[CreateChatCompletionResponse, int]:
        """Generate, and report how much of the prompt the KV cache absorbed.

        The snapshot has to happen on this thread, between the two model
        accesses — `create_chat_completion` overwrites the buffer we compare
        against.
        """
        model = get_model()
        resident = kv_resident_tokens(model)
        # Typed one message at a time: ChatCompletionRequestMessage is a union of
        # TypedDicts, and a bare dict literal is not matched against a union.
        system_message: ChatCompletionRequestSystemMessage = {
            "role": "system",
            "content": system,
        }
        user_message: ChatCompletionRequestUserMessage = {
            "role": "user",
            "content": user,
        }
        messages: list[ChatCompletionRequestMessage] = [system_message, user_message]
        # create_chat_completion returns a response-or-stream union keyed off
        # `stream`, which we never pass — the Iterator arm cannot occur here.
        response = cast(
            "CreateChatCompletionResponse",
            model.create_chat_completion(
                messages=messages,
                max_tokens=max_tokens,
                temperature=0.3,
            ),
        )
        return response, kv_prefix_reused(
            model, resident, response["usage"]["prompt_tokens"]
        )

    async def generate(self, system: str, user: str, max_tokens: int) -> GenResult:
        loop = asyncio.get_running_loop()
        start = time.monotonic()
        response, reused = await loop.run_in_executor(
            None, self._call, system, user, max_tokens
        )
        latency_ms = int((time.monotonic() - start) * 1000)
        usage = response["usage"]
        return GenResult(
            # `content` is Optional on the response message type.
            text=(response["choices"][0]["message"]["content"] or "").strip(),
            provider=self.name,
            model=self.model,
            input_tokens=usage["prompt_tokens"],
            output_tokens=usage["completion_tokens"],
            latency_ms=latency_ms,
            cache_read_tokens=reused,
            cache_write_tokens=None,
        )


class ClaudeRefusal(Exception):
    """Claude declined the request (stop_reason == 'refusal')."""


class _MessagesAPI(Protocol):
    async def create(
        self,
        *,
        model: str,
        max_tokens: int,
        system: Iterable[TextBlockParam],
        messages: Iterable[MessageParam],
    ) -> Message: ...


class _AnthropicClient(Protocol):
    """The slice of AsyncAnthropic this provider actually calls.

    Structural rather than the concrete client so the tests can inject a fake
    without building a real one; AsyncAnthropic satisfies it as-is.
    """

    @property
    def messages(self) -> _MessagesAPI: ...


class ClaudeProvider:
    name = "claude"

    def __init__(
        self, client: _AnthropicClient | None = None, model: str | None = None
    ) -> None:
        self.model = model or settings.claude_model
        if client is None:
            if not settings.anthropic_api_key:
                raise EnvironmentError('Anthropic API key is missing')

            from anthropic import AsyncAnthropic

            client = AsyncAnthropic(api_key=settings.anthropic_api_key)
        self._client = client

    async def generate(self, system: str, user: str, max_tokens: int) -> GenResult:
        start = time.monotonic()
        # Hoisted into annotated locals so the literals are checked against the
        # TypedDicts directly; inferred inline, they stay plain dicts.
        system_blocks: list[TextBlockParam] = [
            {"type": "text", "text": system, "cache_control": CACHE_CONTROL}
        ]
        messages: list[MessageParam] = [{"role": "user", "content": user}]
        response = await self._client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system_blocks,
            messages=messages,
        )
        latency_ms = int((time.monotonic() - start) * 1000)

        if response.stop_reason == "refusal":
            raise ClaudeRefusal(self.model)

        # `content` is a union of block types and only some carry `.text`; the
        # `.type` comparison is what narrows it. Not isinstance — the tests
        # inject duck-typed blocks that are not real TextBlocks. Pyright narrows
        # this correctly; the suppression is for PyCharm, which does not narrow
        # inside a comprehension and flags the non-text members.
        # noinspection PyUnresolvedReferences
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        usage = response.usage
        return GenResult(
            text=text,
            provider=self.name,
            model=self.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=latency_ms,
            cache_read_tokens=usage.cache_read_input_tokens,
            cache_write_tokens=usage.cache_creation_input_tokens,
        )
