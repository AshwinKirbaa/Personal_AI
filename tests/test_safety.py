from mail_agent.extraction import parse_message
from mail_agent.safety import detect_signals, mask_sensitive


def test_mask_sensitive_hides_codes_auth_links_and_financial_identifiers() -> None:
    text = (
        "Your OTP is 482913. Reset at https://accounts.example/reset?token=secret123. "
        "Card 4111 1111 1111 1111 and account 123456789012."
    )

    masked = mask_sensitive(text)

    assert "482913" not in masked
    assert "secret123" not in masked
    assert "4111 1111 1111 1111" not in masked
    assert "123456789012" not in masked
    assert masked.count("[REDACTED") >= 4


def test_mask_sensitive_preserves_dates_and_ordinary_numbers() -> None:
    text = "Interview on 27/11/2026 at 10:30. There are 3 stages and 120 applicants."

    assert mask_sensitive(text) == text


def test_detect_signals_reports_reasons_without_fetching_links() -> None:
    raw = (
        b"From: security@exampl3.com\nTo: me@example.com\nSubject: URGENT login alert\n"
        b"Message-ID: <m1@example.com>\n\nVerify immediately at http://1.2.3.4/login"
    )
    signals = detect_signals(parse_message(raw))

    assert signals.has_urgent_language is True
    assert signals.has_ip_address_link is True
    assert "link uses an IP address" in signals.reasons
    assert signals.is_safe is None

