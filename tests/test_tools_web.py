"""web_search / fetch: provider chain, parsing and failure messages."""

import httpx
import pytest

from zenagent.tools.web import (
    FETCH,
    MAX_FETCH_BYTES,
    MAX_FETCH_TIMEOUT_S,
    WEB_SEARCH,
    net,
    providers,
    registry,
)


def web_request(query: str, limit: int = 5, recency=None):
    from zenagent.tools.web.types import SearchRequest

    return SearchRequest(query=query, limit=limit, recency=recency)


async def call(tool, **args):
    return await tool.execute("call_1", args, None)


DDG_HTML = """
<html><body>
<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=x">
  Example <b>A</b>
</a>
<a class="result__snippet" href="#">First result snippet.</a>
<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fb">
  Example B
</a>
<a class="result__snippet" href="#">Second snippet.</a>
</body></html>
"""


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for name in ("BRAVE_API_KEY", "TAVILY_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ZENAGENT_SEARCH_PROVIDERS", "bing,duckduckgo")
    registry._default_chain = None  # fresh cache per test


BING_HTML = """
<ol id="b_results">
<li class="b_algo"><h2><a href="https://zhihu.example/q/1">Bing <b>hit</b> one</a></h2>
<div class="b_caption"><p>Bing snippet one.</p></div></li>
<li class="b_algo"><h2><a href="https://zhihu.example/q/2">Bing hit two</a></h2>
<div class="b_caption"><p>Bing snippet two.</p></div></li>
</ol>
"""


async def test_duckduckgo_results_are_parsed(monkeypatch):
    async def fake_post(url, **kwargs):
        return httpx.Response(200, text=DDG_HTML, request=httpx.Request("POST", url))

    monkeypatch.setattr(net, "post", fake_post)
    results = await providers.duckduckgo(web_request("example", 5))
    assert [result.url for result in results] == ["https://example.com/a", "https://example.com/b"]
    assert results[0].title == "Example A"
    assert results[0].snippet == "First result snippet."


async def test_bing_results_are_parsed():
    results = providers.parse_bing(BING_HTML, 5)
    assert [result.title for result in results] == ["Bing hit one", "Bing hit two"]
    assert results[0].url == "https://zhihu.example/q/1"
    assert results[0].snippet == "Bing snippet one."


async def test_chain_falls_through_to_duckduckgo_when_bing_is_empty(monkeypatch):
    async def empty_bing(url, **kwargs):
        return httpx.Response(200, text="<html></html>", request=httpx.Request("GET", url))

    async def ddg(url, **kwargs):
        return httpx.Response(200, text=DDG_HTML, request=httpx.Request("POST", url))

    monkeypatch.setattr(net, "get", empty_bing)
    monkeypatch.setattr(net, "post", ddg)
    result = await call(WEB_SEARCH, query="example")
    assert "via DuckDuckGo" in result.content[0].text


async def test_brave_is_preferred_when_a_key_exists(monkeypatch):
    monkeypatch.setenv("BRAVE_API_KEY", "k")
    monkeypatch.setenv("ZENAGENT_SEARCH_PROVIDERS", "brave,bing")
    registry._default_chain = None

    async def fake_get(url, **kwargs):
        payload = {
            "web": {
                "results": [
                    {"title": "Brave hit", "url": "https://brave.example/1", "description": "d"}
                ]
            }
        }
        return httpx.Response(200, json=payload, request=httpx.Request("GET", url))

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(WEB_SEARCH, query="x")
    assert "via Brave" in result.content[0].text
    assert "https://brave.example/1" in result.content[0].text


async def test_search_requires_a_query():
    result = await call(WEB_SEARCH, query="  ")
    assert result.is_error and "query" in result.content[0].text


async def test_search_reports_every_provider_failure(monkeypatch):
    async def boom(url, **kwargs):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(net, "get", boom)
    monkeypatch.setattr(net, "post", boom)
    result = await call(WEB_SEARCH, query="x")
    assert result.is_error
    text = result.content[0].text
    assert "web search failed" in text
    assert "Bing" in text and "DuckDuckGo" in text, "the chain says which providers failed"


async def test_fetch_strips_html_and_reports_status(monkeypatch):
    async def fake_get(url, **kwargs):
        body = "<html><head><style>x{}</style></head><body><h1>Hi</h1><p>Body text</p></body></html>"
        return httpx.Response(
            200, text=body, headers={"content-type": "text/html"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com")
    text = result.content[0].text
    assert "fetched https://example.com (200" in text
    assert "Hi" in text and "Body text" in text
    assert "<h1>" not in text and "x{}" not in text, "tags and styles are stripped"


async def test_fetch_rejects_non_http_urls():
    result = await call(FETCH, url="file:///etc/passwd")
    assert result.is_error and "http" in result.content[0].text


async def test_fetch_caps_the_download_at_the_byte_limit(monkeypatch):
    """The tool asks the network layer for a cap: a 1 GB asset must not be
    buffered in full just to keep 12k characters of it."""
    seen: dict = {}

    async def fake_get(url, **kwargs):
        seen.update(kwargs)
        return httpx.Response(
            200,
            text="ok",
            headers={"content-type": "text/plain"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com")
    assert not result.is_error
    assert seen["max_bytes"] == MAX_FETCH_BYTES
    assert result.details["byte_capped"] is False


async def test_net_get_stops_reading_at_the_byte_cap(monkeypatch):
    """``net.get(max_bytes=...)`` streams and keeps only the cap."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"x" * (2 * 1024 * 1024))
    )
    monkeypatch.setattr(
        net, "_client", lambda: httpx.AsyncClient(transport=transport)
    )

    response = await net.get("https://example.com/huge", max_bytes=1000)

    assert len(response.content) == 1000
    assert response.status_code == 200
    assert response.text.startswith("x")


async def test_fetch_truncates_long_pages(monkeypatch):
    async def fake_get(url, **kwargs):
        return httpx.Response(
            200, text="x" * (__import__("zenagent.tools.web", fromlist=["MAX_FETCH_CHARS"]).MAX_FETCH_CHARS + 100),
            headers={"content-type": "text/plain"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com/big")
    assert "truncated" in result.content[0].text
    assert result.details["truncated"] is True


async def test_deepseek_maps_results_and_cleans_snippets(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    seen: dict = {}

    async def fake_post(url, **kwargs):
        seen.update(kwargs)
        payload = {
            "results": [
                {
                    "title": "Example page",
                    "url": "https://example.com/page#1",
                    "summary": "# Heading\n\nsome  text\nwith breaks",
                    "date": "2025-10-07",
                }
            ]
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(net, "post", fake_post)
    results = await providers.deepseek(web_request("example", 3))
    assert seen["json"]["count"] == 3
    assert seen["headers"]["Authorization"] == "Bearer k"
    assert results[0].url == "https://example.com/page", "fragments are stripped"
    assert "\n" not in results[0].snippet, "snippets are one line"
    assert results[0].published == "2025-10-07"


async def test_deepseek_adds_the_recency_boundary_to_the_query(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    captured: dict = {}

    async def fake_post(url, **kwargs):
        captured.update(kwargs)
        return httpx.Response(200, json={"results": []}, request=httpx.Request("POST", url))

    monkeypatch.setattr(net, "post", fake_post)
    await providers.deepseek(web_request("x", 3, recency="week"))
    assert "after:" in captured["json"]["query"]


async def test_deepseek_without_a_key_is_a_provider_error():
    with pytest.raises(providers.ProviderError):
        await providers.deepseek(web_request("x"))


async def test_tavily_maps_sites_and_cleans_content(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "k")
    seen: dict = {}

    async def fake_post(url, **kwargs):
        seen.update(kwargs["json"])
        payload = {
            "results": [
                {
                    "title": "Docs",
                    "url": "https://docs.example/1#frag",
                    "content": "### Navigation\n\nindex | modules | next\n\nReal body text.",
                }
            ]
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(net, "post", fake_post)
    monkeypatch.setenv("ZENAGENT_SEARCH_PROVIDERS", "tavily")
    registry._default_chain = None
    result = await call(WEB_SEARCH, query="x site:docs.example", recency="week")
    assert seen["include_domains"] == ["docs.example"]
    assert seen["topic"] == "news" and seen["days"] == 7
    text = result.content[0].text
    assert "Real body text." in text
    assert "#frag" not in text, "fragments are stripped from urls"
    snippet_line = text.splitlines()[-1]
    assert "Navigation" in snippet_line and "Real body text." in snippet_line, (
        "the multi-line excerpt is collapsed into the single snippet row"
    )


async def test_snippets_keep_their_content_only_whitespace_collapses(monkeypatch):
    """omp's normalizeSearchText collapses whitespace; it never rewrites text."""
    monkeypatch.setenv("TAVILY_API_KEY", "k")

    async def fake_post(url, **kwargs):
        payload = {"results": [{"title": "t", "url": "https://a/1", "content": "# comment\n\ncode  here"}]}
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(net, "post", fake_post)
    monkeypatch.setenv("ZENAGENT_SEARCH_PROVIDERS", "tavily")
    registry._default_chain = None
    result = await call(WEB_SEARCH, query="x")
    text = result.content[0].text
    assert "# comment" in text, "a leading '#' is content, not markup to strip"
    assert "code here" in text


async def test_fetch_timeout_s_is_forwarded_and_clamped(monkeypatch):
    seen: dict = {}

    async def fake_get(url, **kwargs):
        seen.update(kwargs)
        return httpx.Response(
            200,
            text="ok",
            headers={"content-type": "text/plain"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com", timeout_s=999)
    assert not result.is_error
    assert seen["timeout"] == MAX_FETCH_TIMEOUT_S
    assert result.details["timeout_s"] == MAX_FETCH_TIMEOUT_S


async def test_fetch_defaults_to_the_network_timeout(monkeypatch):
    seen: dict = {}

    async def fake_get(url, **kwargs):
        seen.update(kwargs)
        return httpx.Response(
            200,
            text="ok",
            headers={"content-type": "text/plain"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com")
    assert not result.is_error
    assert "timeout" not in seen
    assert result.details["timeout_s"] is None


# ---------------------------------------------------------------------------
# P2-B: fetch readability heuristic (article/main first, noise removed)
# ---------------------------------------------------------------------------


def _html_response(url: str, body: str):
    return httpx.Response(
        200,
        text=body,
        headers={"content-type": "text/html"},
        request=httpx.Request("GET", url),
    )


async def test_fetch_prefers_the_article_and_drops_page_chrome(monkeypatch):
    body = (
        "<html><body>"
        "<nav>NAVIGATION HOME LOGIN</nav>"
        "<article><h1>Title</h1><p>Useful body text.</p><p>Second para.</p></article>"
        "<footer>FOOTER COPYRIGHT</footer>"
        "</body></html>"
    )

    async def fake_get(url, **kwargs):
        return _html_response(url, body)

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com/post")
    text = result.content[0].text

    assert "Useful body text." in text and "Second para." in text
    assert "NAVIGATION" not in text and "FOOTER COPYRIGHT" not in text
    assert result.details["method"] == "article"
    assert "\n" in text, "block elements become lines, not one giant line"


async def test_fetch_uses_main_when_there_is_no_article(monkeypatch):
    body = "<html><body><nav>menu</nav><main><p>Main content.</p></main></body></html>"

    async def fake_get(url, **kwargs):
        return _html_response(url, body)

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com/main")
    assert "Main content." in result.content[0].text
    assert "menu" not in result.content[0].text
    assert result.details["method"] == "main"


async def test_fetch_falls_back_to_the_whole_body(monkeypatch):
    body = "<html><body><p>Just the body.</p></body></html>"

    async def fake_get(url, **kwargs):
        return _html_response(url, body)

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com/plain")
    assert "Just the body." in result.content[0].text
    assert result.details["method"] == "body"


async def test_fetch_falls_back_when_the_article_is_empty(monkeypatch):
    body = "<html><body><article></article><main><p>Main content.</p></main></body></html>"

    async def fake_get(url, **kwargs):
        return _html_response(url, body)

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com/empty-article")
    assert "Main content." in result.content[0].text
    assert result.details["method"] == "main"


async def test_fetch_prefers_the_real_content_over_a_teaser_card(monkeypatch):
    body = (
        "<html><body>"
        "<article>Read more</article>"
        "<main><p>This is the real body of the page, with enough text to win.</p></main>"
        "</body></html>"
    )

    async def fake_get(url, **kwargs):
        return _html_response(url, body)

    monkeypatch.setattr(net, "get", fake_get)
    result = await call(FETCH, url="https://example.com/teaser")
    text = result.content[0].text
    assert "real body of the page" in text
    assert "Read more" not in text


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080/health",
        "http://[::1]:8080/",
        "http://[::ffff:127.0.0.1]/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://192.168.1.1/",
        "http://0.0.0.0:3000/",
    ],
)
async def test_fetch_blocks_non_public_ips(url):
    result = await call(FETCH, url=url)
    assert result.is_error is True
    assert "blocked" in result.content[0].text.lower()


async def test_net_get_blocks_dns_resolving_to_private_ip(monkeypatch):
    import socket

    class FakeLoop:
        async def getaddrinfo(self, host, port, *, type=0, proto=0, flags=0):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    real_loop = __import__("asyncio").get_running_loop()
    monkeypatch.setattr(real_loop, "getaddrinfo", FakeLoop().getaddrinfo)
    with pytest.raises(net.SSRFBlockedError):
        await net.get("https://rebind.example/secret")


async def test_net_get_blocks_redirect_into_loopback(monkeypatch):
    import socket

    async def fake_getaddrinfo(host, port, *, type=0, proto=0, flags=0):
        ip = "93.184.216.34" if host == "public.example" else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    real_loop = __import__("asyncio").get_running_loop()
    monkeypatch.setattr(real_loop, "getaddrinfo", fake_getaddrinfo)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example":
            return httpx.Response(
                302,
                headers={"Location": "http://127.0.0.1:9000/secret"},
                request=request,
            )
        raise AssertionError("redirect to loopback must never be requested")

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        net,
        "async_client",
        lambda **kwargs: httpx.AsyncClient(transport=transport, **kwargs),
    )
    with pytest.raises(net.SSRFBlockedError):
        await net.get("https://public.example/start")


async def test_net_reuses_shared_client_within_same_event_loop(monkeypatch):
    created = 0

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok", request=request)

    transport = httpx.MockTransport(handler)
    real_async_client = net.async_client

    def counting_client(**kwargs):
        nonlocal created
        created += 1
        return httpx.AsyncClient(transport=transport, **kwargs)

    monkeypatch.setattr(net, "async_client", counting_client)
    net.clear_shared_clients()
    try:
        r1 = await net.get("https://93.184.216.34/a")
        r2 = await net.get("https://93.184.216.34/b")
        assert r1.status_code == 200 and r2.status_code == 200
        assert created == 1
    finally:
        net.clear_shared_clients()
        monkeypatch.setattr(net, "async_client", real_async_client)
