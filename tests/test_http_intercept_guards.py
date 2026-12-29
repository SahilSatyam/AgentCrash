"""Scope guards for the HTTP interceptor."""

import pytest

from agentcrash.http_intercept import _should_read_body


@pytest.mark.parametrize(
    "content_type,expected",
    [
        ("", True),
        ("application/json", True),
        ("application/json; charset=utf-8", True),
        ("application/problem+json", True),
        ("application/octet-stream", False),
        ("multipart/form-data; boundary=x", False),
        ("text/event-stream", False),
    ],
)
def test_only_json_and_unlabelled_bodies_are_buffered(content_type, expected):
    assert _should_read_body(content_type) is expected
