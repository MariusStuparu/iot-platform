import numpy as np

from src.providers import GenResult, LocalProvider, prompt_token_split


class _FakeLlama:
    """Mimics the parts of llama_cpp.Llama the provider inspects.

    `input_ids` is the full token buffer and `n_tokens` the live length, exactly
    as llama.cpp maintains them — so the real prefix-match helper runs against
    this fake unmodified.
    """

    def __init__(self, resident=(), prompt=(1, 2, 3), completion=(7, 7)):
        self.input_ids = np.zeros(512, dtype=np.intc)
        self.input_ids[: len(resident)] = resident
        self.n_tokens = len(resident)
        self._prompt = prompt
        self._completion = completion

    def create_chat_completion(self, messages, max_tokens, temperature):
        assert messages[0]["role"] == "system"
        assert messages[1]["role"] == "user"
        # llama.cpp leaves the buffer holding prompt tokens then completion tokens
        seq = list(self._prompt) + list(self._completion)
        self.input_ids[: len(seq)] = seq
        self.n_tokens = len(seq)
        return {
            "choices": [{"message": {"content": "  hello world  "}}],
            "usage": {
                "prompt_tokens": len(self._prompt),
                "completion_tokens": len(self._completion),
            },
        }


async def test_local_provider_returns_genresult(monkeypatch):
    fake = _FakeLlama(prompt=tuple(range(42)), completion=tuple(range(7)))
    monkeypatch.setattr("src.providers.get_model", lambda: fake)
    p = LocalProvider()
    result = await p.generate("sys", "user", max_tokens=256)
    assert isinstance(result, GenResult)
    assert result.provider == "local"
    assert result.text == "hello world"        # stripped
    assert result.input_tokens == 42
    assert result.output_tokens == 7
    assert result.latency_ms >= 0


async def test_local_provider_reports_reused_prefix(monkeypatch):
    """llama.cpp reuses the longest common prefix already in the KV cache.

    Here [1,2,3] is resident and the next prompt is [1,2,3,9,9,9], so three
    tokens are reused and only the tail is evaluated.
    """
    fake = _FakeLlama(resident=(1, 2, 3), prompt=(1, 2, 3, 9, 9, 9))
    monkeypatch.setattr("src.providers.get_model", lambda: fake)
    result = await LocalProvider().generate("sys", "user", max_tokens=256)
    assert result.cache_read_tokens == 3
    # nothing is "written" to a cache locally — the KV state is the cache
    assert result.cache_write_tokens is None


async def test_local_provider_reports_no_reuse_on_cold_model(monkeypatch):
    fake = _FakeLlama(resident=(), prompt=(1, 2, 3))
    monkeypatch.setattr("src.providers.get_model", lambda: fake)
    result = await LocalProvider().generate("sys", "user", max_tokens=256)
    assert result.cache_read_tokens == 0


async def test_local_provider_never_counts_the_whole_prompt_as_reused(monkeypatch):
    """An identical repeat prompt still re-evaluates its final token.

    llama.cpp matches against `tokens[:-1]`, so a full hit reports len-1. Without
    the clamp we would report a 100% reuse rate that never actually happens.
    """
    fake = _FakeLlama(resident=(1, 2, 3, 4), prompt=(1, 2, 3, 4))
    monkeypatch.setattr("src.providers.get_model", lambda: fake)
    result = await LocalProvider().generate("sys", "user", max_tokens=256)
    assert result.cache_read_tokens == 3


def test_prompt_token_split_claude_adds_cache_reads():
    """Claude's input_tokens is the uncached remainder — cache reads sit outside
    it, so the two simply add up."""
    r = GenResult("t", "claude", "m", input_tokens=400, output_tokens=9,
                  latency_ms=1, cache_read_tokens=2048, cache_write_tokens=0)
    assert prompt_token_split(r) == (2048, 400)


def test_prompt_token_split_local_subtracts_reused_prefix():
    """llama.cpp's prompt_tokens is the *whole* prompt including the reused
    prefix, so reuse must be subtracted or it gets double-counted."""
    r = GenResult("t", "local", "m", input_tokens=2400, output_tokens=9,
                  latency_ms=1, cache_read_tokens=170, cache_write_tokens=None)
    assert prompt_token_split(r) == (170, 2230)


def test_prompt_token_split_tolerates_missing_counts():
    r = GenResult("t", "local", "m", input_tokens=None, output_tokens=None, latency_ms=1)
    assert prompt_token_split(r) == (0, 0)
