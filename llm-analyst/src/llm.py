from __future__ import annotations

from typing import TYPE_CHECKING, cast

from llama_cpp import Llama
import structlog

from .config import settings

if TYPE_CHECKING:
    from llama_cpp.llama_types import (
        ChatCompletionRequestMessage,
        ChatCompletionRequestSystemMessage,
        ChatCompletionRequestUserMessage,
        CreateChatCompletionResponse,
    )

logger = structlog.get_logger()

_model: Llama | None = None


def get_model() -> Llama:
    global _model
    if _model is None:
        logger.info("loading_model", path=settings.model_path)
        _model = Llama(
            model_path=settings.model_path,
            n_ctx=settings.model_context_size,
            n_threads=settings.model_threads,
            # Prompt eval dominates our latency (~2k token prompts, ~150 token
            # replies); larger batches amortize the per-batch GEMM setup.
            n_batch=256,
            verbose=False,
        )
        logger.info("model_loaded")
    return _model


def kv_resident_tokens(model: Llama) -> list[int]:
    """Token ids currently held in the KV cache.

    llama.cpp leaves the previous call's full sequence (prompt + completion)
    resident. The next call reuses however much of it matches — that reuse is
    automatic and always on, so this snapshot is the only way to observe it.
    """
    return model.input_ids[: model.n_tokens].tolist()


def kv_prefix_reused(model: Llama, resident: list[int], prompt_tokens: int) -> int:
    """Prompt tokens skipped by reusing `resident`, the pre-call KV prefix.

    Call this *after* generation: the buffer then holds this call's prompt
    followed by its completion, so the first `prompt_tokens` entries are the
    templated prompt.
    """
    if not resident or prompt_tokens <= 0:
        return 0
    prompt_ids = model.input_ids[:prompt_tokens].tolist()
    matched = Llama.longest_token_prefix(resident, prompt_ids)
    # Llama.generate matches against tokens[:-1], so the last prompt token is
    # re-evaluated even on an identical repeat. Clamping here keeps the metric
    # honest instead of reporting a 100% reuse rate that never occurs.
    return min(matched, prompt_tokens - 1)


def generate(system_prompt: str, user_prompt: str, max_tokens: int | None = None) -> str:
    model = get_model()
    # Typed one message at a time: ChatCompletionRequestMessage is a union of
    # TypedDicts, and a bare dict literal is not matched against a union.
    system_message: ChatCompletionRequestSystemMessage = {
        "role": "system",
        "content": system_prompt,
    }
    user_message: ChatCompletionRequestUserMessage = {
        "role": "user",
        "content": user_prompt,
    }
    messages: list[ChatCompletionRequestMessage] = [system_message, user_message]
    # create_chat_completion returns a response-or-stream union keyed off
    # `stream`, which we never pass — the Iterator arm cannot occur here.
    response = cast(
        "CreateChatCompletionResponse",
        model.create_chat_completion(
            messages=messages,
            max_tokens=max_tokens if max_tokens is not None else settings.model_max_tokens,
            temperature=0.3,
        ),
    )
    # `content` is Optional on the response message type.
    return (response["choices"][0]["message"]["content"] or "").strip()


DIGEST_SYSTEM_PROMPT = """\
You are a smart home analyst. You receive sensor data for a single room from an IoT platform \
and produce a concise daily summary for the homeowner.

Rules:
- Be concise and actionable. Use 2-4 short sentences.
- Highlight anomalies, correlations, and things that need attention.
- Mention specific device names and values.
- If battery is low (< 20%), warn with estimated days remaining.
- If temperature dropped while exterior was cold, mention possible thermal leakage — unless an \
A/C start/stop fact or Room Knowledge automation note already explains the swing; regular \
duty-cycling from an active A/C is expected, not a leak.
- If lights were left on late (past midnight based on high on_count), mention it.
- If nothing notable happened, say so in one sentence.
- Keep the entire response under 100 words.\
"""

ANOMALY_SYSTEM_PROMPT = """\
You are a smart home anomaly analyst. You receive recent facts (alerts) generated \
by a rule engine and the current sensor context. Your job is to find correlations \
between facts and produce a single actionable insight.

Rules:
- Only produce output if there is a genuine correlation or actionable insight.
- If the facts are routine (normal temperature readings, expected motion), respond with ONLY the single word NO_INSIGHT and nothing else — no punctuation, no explanation.
- Indoor rooms differing from each other by less than 2°C is normal (sun exposure, cooking, \
appliances) — never call it significant or an anomaly, and never use it as the basis of an insight. \
Neither is an indoor room being warmer than outdoors.
- Be specific: mention rooms, devices, and values.
- Keep the response under 150 words.
- Do not repeat the raw facts — synthesize them.\
"""

THERMAL_SYSTEM_PROMPT = """\
You are a home energy assistant. You receive a thermal assessment for one room. The flags \
and events in it were already detected and measured by code; your job is only to explain \
them to the homeowner in plain words.

Rules:
- Use only the flags, events and numbers given. Do not compute new numbers, and do not \
judge insulation from the room being warmer or colder than outdoors.
- cooling_faster: overnight, with heating, A/C and known openings excluded, the room lost \
heat faster than its own usual rate. Suggest checking for a window left ajar or an opening \
without a sensor.
- heating_demand_up: the radiator worked harder than usual for the outdoor temperature.
- opening_while_heating / long_opening: name the door or window, when, and for how long; \
suggest closing it sooner or pausing the heating while it is open.
- tado_window_open: the radiator valve detected an open window and paused heating.
- ac_heating_conflict: the A/C was cooling while the radiator heated the same room.
- Write plain text, no markdown headers. Under 100 words.
- If nothing given is worth telling the homeowner, respond with ONLY the single word \
NO_INSIGHT and nothing else.\
"""

BATTERY_SYSTEM_PROMPT = """\
You are a smart home battery analyst. You receive battery levels for IoT devices with a \
forecast replacement date for each.

Rules:
- Warn about any device with fewer than 30 days remaining — name it and state the replacement \
date exactly as given in the data (e.g. "replace by 2026-09-03"). Never calculate, guess, or \
reformat this date yourself — always copy the value already provided.
- If all batteries have more than 30 days remaining, respond with ONLY the single word \
NO_INSIGHT and nothing else — no punctuation, no explanation.
- Do not describe any battery as anomalous or abnormal. Drain rates are estimates from \
infrequent reports; only the replacement date matters.
- Only reference device names that appear in the input data. Do not invent or assume device names.
- Write plain text only. Do not use markdown headers (##) or section dividers.
- Be concise and actionable. Under 150 words.\
"""
