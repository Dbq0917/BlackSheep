"""
Tests for strict, deterministic query string parsing and lenient JSON body
handling.
"""

import time
from dataclasses import dataclass

import pytest

from blacksheep import Request, Response, text
from blacksheep.exceptions import BadRequest, BadRequestFormat
from blacksheep.server.bindings import FromBody, FromJSON, FromQuery
from blacksheep.testing.helpers import get_example_scope
from blacksheep.testing.messages import MockReceive, MockSend
from blacksheep.url import InvalidQueryStringError, QueryParams, parse_query_string


def test_parse_query_string_single_value():
    query = parse_query_string("a=1")
    assert query == {"a": ["1"]}
    assert query["a"] == ["1"]


def test_parse_query_string_repeated_key_keeps_all_values_in_order():
    query = parse_query_string("a=1&a=2&a=3")
    assert query == {"a": ["1", "2", "3"]}


def test_parse_query_string_keeps_empty_values():
    assert parse_query_string("a=") == {"a": [""]}
    assert parse_query_string("a") == {"a": [""]}
    assert parse_query_string("a=&b") == {"a": [""], "b": [""]}


def test_parse_query_string_decodes_percent_escapes():
    assert parse_query_string("a=%2B") == {"a": ["+"]}
    assert parse_query_string("a=%20") == {"a": [" "]}
    assert parse_query_string("a=%C3%A9") == {"a": ["é"]}
    assert parse_query_string("a%20b=c") == {"a b": ["c"]}


def test_parse_query_string_decodes_plus_as_space():
    assert parse_query_string("a=b+c") == {"a": ["b c"]}
    assert parse_query_string("a+key=value") == {"a key": ["value"]}


def test_parse_query_string_lookup_is_case_insensitive():
    query = parse_query_string("Page=3&FILTER=abc")
    assert query["page"] == ["3"]
    assert query["PAGE"] == ["3"]
    assert query.get("filter") == ["abc"]
    assert "Filter" in query
    # original keys and order are preserved when iterating
    assert list(query.keys()) == ["Page", "FILTER"]


def test_parse_query_string_exact_match_wins_over_case_insensitive():
    query = parse_query_string("a=1&A=2")
    assert query["a"] == ["1"]
    assert query["A"] == ["2"]


def test_parse_query_string_is_deterministic():
    raw = "b=2&a=1&c=3&a=4"
    first = parse_query_string(raw)
    second = parse_query_string(raw)
    assert first == second
    assert list(first.keys()) == ["b", "a", "c"]
    assert first["a"] == ["1", "4"]


@pytest.mark.parametrize("value", ["%zz", "%", "%2", "100%", "a=%1x"])
def test_parse_query_string_rejects_malformed_percent_escapes(value):
    with pytest.raises(InvalidQueryStringError):
        parse_query_string(value)


def test_parse_query_string_rejects_invalid_utf8():
    with pytest.raises(InvalidQueryStringError):
        parse_query_string("a=%ff%fe")


def test_request_query_is_cached():
    request = Request("GET", b"/items?page=2&tag=a&tag=b", None)
    first = request.query
    assert first is request.query
    assert isinstance(first, QueryParams)


def test_request_query_raises_bad_request_for_malformed_query():
    request = Request("GET", b"/items?page=%zz", None)
    with pytest.raises(BadRequest):
        request.query


def test_request_query_raises_bad_request_for_invalid_utf8():
    request = Request("GET", b"/items", None)
    request._raw_query = b"page=\xff"
    with pytest.raises(BadRequest):
        request.query


def test_request_query_repeated_access_is_fast():
    request = Request(
        "GET",
        b"/items?page=2&filter=abc+def&sort=name&tag=x&tag=y&sku=A%2B1",
        None,
    )
    assert request.query == {
        "page": ["2"],
        "filter": ["abc def"],
        "sort": ["name"],
        "tag": ["x", "y"],
        "sku": ["A+1"],
    }
    start = time.perf_counter()
    for _ in range(5000):
        query = request.query
        query.get("filter")
        query.get("tag")
        query.get("sku")
    elapsed = time.perf_counter() - start
    assert elapsed < 0.2


async def test_handler_binds_single_query_value_as_scalar(app):
    @app.router.get("/")
    async def home(q: FromQuery[str]):
        assert q.value == "x"
        return Response(200)

    await app(
        get_example_scope("GET", "/", [], query=b"q=x"), MockReceive(), MockSend()
    )
    assert app.response.status == 200


async def test_handler_binds_repeated_query_key_as_list(app):
    @app.router.get("/")
    async def home(tag: FromQuery[list[str]]):
        assert tag.value == ["a", "b", "c"]
        return Response(200)

    await app(
        get_example_scope("GET", "/", [], query=b"tag=a&tag=b&tag=c"),
        MockReceive(),
        MockSend(),
    )
    assert app.response.status == 200


async def test_handler_binds_empty_query_values(app):
    @app.router.get("/")
    async def home(q: FromQuery[str]):
        assert q.value == ""
        return Response(200)

    for raw_query in (b"q=", b"q"):
        await app(
            get_example_scope("GET", "/", [], query=raw_query),
            MockReceive(),
            MockSend(),
        )
        assert app.response.status == 200


async def test_handler_binds_plus_and_percent_encoded_values(app):
    @app.router.get("/")
    async def home(q: FromQuery[str]):
        return text(q.value)

    await app(
        get_example_scope("GET", "/", [], query=b"q=a%2Bb"),
        MockReceive(),
        MockSend(),
    )
    assert app.response.status == 200
    assert (await app.response.text()) == "a+b"

    await app(
        get_example_scope("GET", "/", [], query=b"q=a+b"),
        MockReceive(),
        MockSend(),
    )
    assert app.response.status == 200
    assert (await app.response.text()) == "a b"


async def test_handler_binds_query_key_case_insensitively(app):
    @app.router.get("/")
    async def home(page: FromQuery[int]):
        assert page.value == 3
        return Response(200)

    await app(
        get_example_scope("GET", "/", [], query=b"Page=3"), MockReceive(), MockSend()
    )
    assert app.response.status == 200


async def test_handler_rejects_malformed_query_string(app):
    @app.router.get("/")
    async def home(q: FromQuery[str]):
        raise AssertionError("The handler must not be called")

    await app(
        get_example_scope("GET", "/", [], query=b"q=%zz"), MockReceive(), MockSend()
    )
    assert app.response.status == 400


@dataclass
class Order:
    sku: str
    qty: int


async def test_from_json_binds_text_plain_json_body(app):
    @app.router.post("/")
    async def home(order: FromJSON[Order]):
        assert order.value == Order(sku="A+1", qty=3)
        return Response(200)

    content = b'{"sku":"A+1","qty":3}'
    await app(
        get_example_scope(
            "POST",
            "/",
            [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(content)).encode()),
            ],
        ),
        MockReceive([content]),
        MockSend(),
    )
    assert app.response.status == 200


async def test_from_json_binds_json_body_without_content_type(app):
    @app.router.post("/")
    async def home(order: FromJSON[Order]):
        assert order.value == Order(sku="A+1", qty=3)
        return Response(200)

    content = b'{"sku":"A+1","qty":3}'
    await app(
        get_example_scope(
            "POST", "/", [(b"content-length", str(len(content)).encode())]
        ),
        MockReceive([content]),
        MockSend(),
    )
    assert app.response.status == 200


async def test_from_json_rejects_unparseable_text_plain_body(app):
    @app.router.post("/")
    async def home(order: FromJSON[Order]):
        raise AssertionError("The handler must not be called")

    content = b"this is not JSON"
    await app(
        get_example_scope(
            "POST",
            "/",
            [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(content)).encode()),
            ],
        ),
        MockReceive([content]),
        MockSend(),
    )
    assert app.response.status == 400


async def test_from_body_binds_text_plain_json_body(app):
    @app.router.post("/")
    async def home(order: FromBody[Order]):
        assert order.value == Order(sku="A+1", qty=3)
        return Response(200)

    content = b'{"sku":"A+1","qty":3}'
    await app(
        get_example_scope(
            "POST",
            "/",
            [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(content)).encode()),
            ],
        ),
        MockReceive([content]),
        MockSend(),
    )
    assert app.response.status == 200


async def test_request_json_reads_text_plain_body(app):
    @app.router.post("/")
    async def home(request):
        data = await request.json()
        assert data == {"sku": "A+1", "qty": 3}
        return Response(200)

    content = b'{"sku":"A+1","qty":3}'
    await app(
        get_example_scope(
            "POST",
            "/",
            [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(content)).encode()),
            ],
        ),
        MockReceive([content]),
        MockSend(),
    )
    assert app.response.status == 200


async def test_request_json_raises_for_unparseable_text_plain_body():
    from blacksheep.contents import Content

    request = Request("POST", b"/", [(b"content-type", b"text/plain")]).with_content(
        Content(b"text/plain", b"not json at all")
    )

    with pytest.raises(BadRequestFormat):
        await request.json()


async def test_request_json_still_ignores_declared_non_json_content():
    from blacksheep.contents import Content

    request = Request(
        "POST",
        b"/",
        [(b"content-type", b"application/x-www-form-urlencoded")],
    ).with_content(Content(b"application/x-www-form-urlencoded", b'{"sku":"A+1"}'))

    assert await request.json() is None
