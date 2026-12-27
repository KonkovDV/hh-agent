"""Контракты на границах правил. Запускаются также на временных копиях пакета."""

from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest

from hh_agent.interfaces import mcp_framing
from hh_agent.safety.jcs_merkle import JcsError, canonicalize_jcs
from hh_agent.safety.mandate_outbox import MandateAuthority
from hh_agent.safety.notary import NotaryOutcome, compute_package_outcome
from hh_agent.safety.url_guard import UnsafeUrlError, check_url_syntax


def test_one_warning_changes_outcome():
    result = compute_package_outcome(error_count=0, warning_count=1, intake_blocked=False, hitl_requires_review=False)
    assert result == NotaryOutcome.PASS_WITH_WARNINGS


def test_minimum_mandate_lifetime():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    authority = MandateAuthority(bytes(range(32)))
    mandate = authority.issue("job", "slot", "letter", ttl_minutes=0, now=start)
    assert datetime.fromisoformat(mandate.expires_at) == start + timedelta(minutes=1)


def test_json_integer_range():
    for sign in (-1, 1):
        limit = sign * (2**53 - 1)
        assert canonicalize_jcs(limit) == str(limit)
        with pytest.raises(JcsError):
            canonicalize_jcs(limit + sign)


def test_metadata_exception_is_narrow():
    check_url_syntax("https://100.100.100.201", allow_private=True)
    with pytest.raises(UnsafeUrlError):
        check_url_syntax("https://100.100.100.200", allow_private=True)


def test_frame_limit_is_inclusive(monkeypatch):
    monkeypatch.setattr(mcp_framing, "MAX_MESSAGE_BYTES", 64)
    body = b"{}" + b" " * 62
    assert mcp_framing.read_frame(BytesIO(b"Content-Length: 64\r\n\r\n" + body)) == ({}, True)
    with pytest.raises(mcp_framing.FramingError):
        mcp_framing.read_frame(BytesIO(b"Content-Length: 65\r\n\r\n" + body + b" "))
