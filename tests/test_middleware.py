"""Tests for the Hyperview request detector and the middleware."""

import asyncio
import threading
from typing import Never

import pytest
from asgiref.sync import iscoroutinefunction
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.test import RequestFactory

import dj_hyperview
from dj_hyperview.middleware import (
    HYPERVIEW_VERSION_HEADER,
    HyperviewMiddleware,
    HyperviewRequestDetails,
    detect_hyperview_request,
)


def test_detector_exposes_claimed_hyperview_version() -> None:
    """Detector exposes claimed Hyperview version."""
    request = RequestFactory().get(
        "/screen",
        headers={"X-Hyperview-Version": "0.110.0"},
    )

    details = detect_hyperview_request(request)

    assert isinstance(details, HyperviewRequestDetails)
    assert bool(details) is True
    assert details.is_hyperview is True
    assert details.version == "0.110.0"


@pytest.mark.parametrize(
    "version",
    ["0", "v1", "0.111.0-rc.1", "1.2.3+build_5", pytest.param("A" + "z" * 63, id="64")],
)
def test_detector_keeps_version_tokens_that_match_the_grammar(version: str) -> None:
    """Detector keeps version tokens that match the grammar.

    Args:
        version: Value of the Hyperview version header.
    """
    request = RequestFactory().get("/screen", headers={"X-Hyperview-Version": version})

    assert detect_hyperview_request(request).version == version


@pytest.mark.parametrize(
    "version",
    [
        "",
        " ",
        ".1",
        "-1",
        "1 0",
        "1.0\n",
        "0.110.0\r\nSet-Cookie: x=1",
        "<script>",
        "\u0663.0",
        pytest.param("a" * 65, id="65-characters"),
        pytest.param("a" * 5_000, id="5000-characters"),
    ],
)
def test_detector_claims_hyperview_but_drops_a_malformed_version(version: str) -> None:
    """Detector claims Hyperview but drops a malformed version.

    Args:
        version: Value of the Hyperview version header.
    """
    request = RequestFactory().get("/screen", headers={"X-Hyperview-Version": version})

    details = detect_hyperview_request(request)

    assert details.is_hyperview is True
    assert details.version is None


def test_detector_treats_an_unparseable_accept_header_as_not_hyperview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Detector treats an unparseable Accept header as not Hyperview.

    Args:
        monkeypatch: Makes the request accepts method raise a header parse error.
    """
    request = RequestFactory().get(
        "/screen", headers={"Accept": "application/vnd.hyperview+xml"}
    )

    def reject(media_type: str) -> Never:
        raise ValueError("Unable to parse header parameters (value too long).")

    monkeypatch.setattr(request, "accepts", reject)

    details = detect_hyperview_request(request)

    assert details.is_hyperview is False
    assert details.version is None


def test_middleware_survives_an_oversized_accept_token() -> None:
    """Middleware survives an oversized Accept token."""
    accept = "application/vnd.hyperview+xml, " + "x" * 10_001
    request = RequestFactory().get("/screen", headers={"Accept": accept})
    expected = HttpResponse("screen")

    response = HyperviewMiddleware(lambda incoming_request: expected)(request)

    assert response is expected
    assert isinstance(request.hyperview, HyperviewRequestDetails)


@pytest.mark.parametrize(
    "accept",
    [
        "application/xml, application/vnd.hyperview+xml",
        "application/vnd.hyperview_fragment+xml; q=0.8, text/html",
    ],
)
def test_detector_accepts_explicit_hyperview_media_types(accept: str | None) -> None:
    """Detector accepts explicit Hyperview media types.

    Args:
        accept: Value of the Accept header, or None to omit it.
    """
    request = RequestFactory().get("/screen", headers={"Accept": accept})

    details = detect_hyperview_request(request)

    assert bool(details) is True
    assert details.is_hyperview is True
    assert details.version is None


@pytest.mark.parametrize(
    "accept",
    [None, "*/*", "application/xml", "application/vnd.hyperview+xml; q=0"],
)
def test_detector_rejects_generic_or_unacceptable_requests(accept: str | None) -> None:
    """Detector rejects generic or unacceptable requests.

    Args:
        accept: Value of the Accept header, or None to omit it.
    """
    headers = {"Accept": accept} if accept is not None else {}
    request = RequestFactory().get("/screen", headers=headers)

    details = detect_hyperview_request(request)

    assert bool(details) is False
    assert details.is_hyperview is False
    assert details.version is None


def test_sync_middleware_attaches_marker_and_preserves_response() -> None:
    """Sync middleware attaches marker and preserves response."""
    request = RequestFactory().get(
        "/screen",
        headers={"X-Hyperview-Version": "0.110.0"},
    )
    expected = HttpResponse(
        "screen",
        status=206,
        headers={"X-Screen": "partial"},
    )

    def get_response(incoming_request: HttpRequest) -> HttpResponse:
        assert incoming_request.hyperview.version == "0.110.0"
        return expected

    middleware = HyperviewMiddleware(get_response)
    response = middleware(request)

    assert middleware.sync_capable is True
    assert middleware.async_capable is True
    assert iscoroutinefunction(middleware) is False
    assert response is expected
    assert response.status_code == 206
    assert response.headers["X-Screen"] == "partial"


def test_async_middleware_is_native_and_matches_sync_contract() -> None:
    """Async middleware is native and matches sync contract."""
    request = RequestFactory().get(
        "/screen",
        headers={"Accept": "application/vnd.hyperview+xml"},
    )
    expected = HttpResponse(
        "screen",
        status=207,
        headers={"X-Screen": "multi-status"},
    )
    caller_thread = threading.get_ident()

    async def get_response(incoming_request: HttpRequest) -> HttpResponse:
        assert threading.get_ident() == caller_thread
        assert bool(incoming_request.hyperview) is True
        assert incoming_request.hyperview.version is None
        return expected

    async def call_middleware() -> HttpResponse:
        middleware = HyperviewMiddleware(get_response)
        assert iscoroutinefunction(middleware) is True
        return await middleware(request)

    response = asyncio.run(call_middleware())

    assert response is expected
    assert response.status_code == 207
    assert response.headers["X-Screen"] == "multi-status"


def test_middleware_does_not_bypass_django_csrf_protection() -> None:
    """Middleware does not bypass Django CSRF protection."""
    request = RequestFactory().post(
        "/mutate",
        {"value": "changed"},
        headers={"X-Hyperview-Version": "0.110.0"},
    )

    def protected_view(incoming_request: HttpRequest) -> HttpResponse:
        return HttpResponse("mutated")

    csrf_middleware = CsrfViewMiddleware(protected_view)

    def django_handler(incoming_request: HttpRequest) -> HttpResponse | None:
        assert bool(incoming_request.hyperview) is True
        return csrf_middleware.process_view(
            incoming_request,
            protected_view,
            (),
            {},
        )

    response = HyperviewMiddleware(django_handler)(request)

    assert response.status_code == 403


def test_request_integration_api_is_exported_from_package_namespace() -> None:
    """Request integration API is exported from package namespace."""
    assert dj_hyperview.HYPERVIEW_VERSION_HEADER == HYPERVIEW_VERSION_HEADER
    assert dj_hyperview.HyperviewMiddleware is HyperviewMiddleware
    assert dj_hyperview.HyperviewRequestDetails is HyperviewRequestDetails
    assert dj_hyperview.detect_hyperview_request is detect_hyperview_request


def test_middleware_adds_no_vary_header_to_the_response() -> None:
    """Detection is not negotiation: a caching layer must be told what varies."""
    request = RequestFactory().get(
        "/screen",
        headers={"X-Hyperview-Version": "0.111.0", "Accept": "application/xml"},
    )

    response = HyperviewMiddleware(lambda incoming_request: HttpResponse("screen"))(
        request
    )

    assert "Vary" not in response.headers
