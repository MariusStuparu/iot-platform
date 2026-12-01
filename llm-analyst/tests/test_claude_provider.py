import pytest

from src.providers import ClaudeProvider, ClaudeRefusal, GenResult


class _Block:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _Usage:
    def __init__(self, cache_read=0, cache_creation=0):
        self.input_tokens = 100
        self.output_tokens = 20
        self.cache_read_input_tokens = cache_read
        self.cache_creation_input_tokens = cache_creation


class _Resp:
    def __init__(self, stop_reason="end_turn", text="claude says hi", usage=None):
        self.stop_reason = stop_reason
        self.content = [_Block(text)]
        self.usage = usage if usage is not None else _Usage()


class _FakeMessages:
    def __init__(self, resp):
        self._resp = resp
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._resp


class _FakeClient:
    def __init__(self, resp):
        self.messages = _FakeMessages(resp)


async def test_claude_provider_maps_response():
    client = _FakeClient(_Resp())
    p = ClaudeProvider(client=client, model="claude-haiku-4-5")
    result = await p.generate("sys", "user", max_tokens=256)
    assert isinstance(result, GenResult)
    assert result.provider == "claude"
    assert result.model == "claude-haiku-4-5"
    assert result.text == "claude says hi"
    assert result.input_tokens == 100
    assert result.output_tokens == 20
    sent = client.messages.calls[0]
    assert sent["model"] == "claude-haiku-4-5"
    assert sent["max_tokens"] == 256
    assert sent["messages"] == [{"role": "user", "content": "user"}]


async def test_claude_provider_raises_on_refusal():
    client = _FakeClient(_Resp(stop_reason="refusal", text=""))
    p = ClaudeProvider(client=client, model="claude-haiku-4-5")
    with pytest.raises(ClaudeRefusal):
        await p.generate("sys", "user", max_tokens=256)


async def test_claude_provider_marks_system_block_cacheable():
    """The breakpoint goes on the system block — the only stable prefix we have.

    Prompts render tools -> system -> messages, so a marker here caches
    everything ahead of the per-room user payload.
    """
    client = _FakeClient(_Resp())
    p = ClaudeProvider(client=client, model="claude-haiku-4-5")
    await p.generate("sys", "user", max_tokens=256)
    system = client.messages.calls[0]["system"]
    assert system == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]


async def test_claude_provider_reports_cache_tokens():
    client = _FakeClient(_Resp(usage=_Usage(cache_read=2048, cache_creation=512)))
    p = ClaudeProvider(client=client, model="claude-haiku-4-5")
    result = await p.generate("sys", "user", max_tokens=256)
    assert result.cache_read_tokens == 2048
    assert result.cache_write_tokens == 512
    # input_tokens is the *uncached remainder*, not the whole prompt
    assert result.input_tokens == 100


async def test_claude_provider_reports_zero_cache_tokens_when_dormant():
    """Under the model's minimum cacheable prefix the API silently declines to
    cache: no error, just zeros. This is the expected steady state on Haiku 4.5,
    whose floor (4096 tokens) is far above our ~2.6k prompts."""
    client = _FakeClient(_Resp())
    p = ClaudeProvider(client=client, model="claude-haiku-4-5")
    result = await p.generate("sys", "user", max_tokens=256)
    assert result.cache_read_tokens == 0
    assert result.cache_write_tokens == 0
