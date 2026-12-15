import httpx
import pytest

from zenagent.providers.discover import fetch_provider_models


def _mock_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_fetch_openai_models():
    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.example.com/v1/models"
        assert req.headers.get("authorization") == "Bearer sk-test"
        return httpx.Response(200, json={"data": [{"id": "o3-mini"}, {"id": "gpt-4.1"}]})

    async with _mock_client(handler) as client:
        res = await fetch_provider_models(
            "https://api.example.com/v1", "openai-completions", "sk-test", client=client
        )
    assert res.supported is True
    assert res.models == ["gpt-4.1", "o3-mini"]


@pytest.mark.asyncio
async def test_fetch_anthropic_and_google_models():
    def anth_handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.anthropic.com/v1/models"
        assert req.headers.get("x-api-key") == "sk-ant"
        return httpx.Response(200, json={"data": [{"id": "claude-sonnet-4-5"}]})

    async with _mock_client(anth_handler) as client:
        res = await fetch_provider_models(
            "https://api.anthropic.com", "anthropic-messages", "sk-ant", client=client
        )
    assert res.supported is True and res.models == ["claude-sonnet-4-5"]

    def google_handler(req: httpx.Request) -> httpx.Response:
        assert "key=gk-1" in str(req.url)
        return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-pro"}]})

    async with _mock_client(google_handler) as client:
        res = await fetch_provider_models(
            "https://generativelanguage.googleapis.com/v1beta",
            "google-generative-ai",
            "gk-1",
            client=client,
        )
    assert res.supported is True and res.models == ["gemini-2.5-pro"]


@pytest.mark.asyncio
async def test_fetch_404_and_multi_protocol_degrade_gracefully():
    res_mp = await fetch_provider_models("https://opencode.ai/v1", "", "k")
    assert res_mp.supported is False and res_mp.models == []

    async with _mock_client(lambda _: httpx.Response(404)) as client:
        res_404 = await fetch_provider_models(
            "https://api.example.com/v1", "openai-completions", "k", client=client
        )
    assert res_404.supported is False and res_404.models == [] and res_404.message
