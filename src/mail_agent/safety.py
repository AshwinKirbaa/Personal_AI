import re

from pydantic import BaseModel, ConfigDict

from mail_agent.extraction import ParsedMessage


class SafetySignals(BaseModel):
    model_config = ConfigDict(frozen=True)

    has_urgent_language: bool
    has_ip_address_link: bool
    reasons: tuple[str, ...]
    is_safe: None = None


_AUTH_URL = re.compile(
    r"https?://[^\s]+(?:reset|verify|login|auth|token)[^\s]*", re.IGNORECASE
)
_OTP = re.compile(r"(?i)\b(otp|code|verification code)(\s+(?:is|:))?\s*\d{4,8}\b")
_CARD = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_ACCOUNT = re.compile(r"(?i)\b(account|a/c)(\s+(?:number|no\.?))?\s*[:#-]?\s*\d{9,18}\b")
_IP_LINK = re.compile(r"https?://(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?:/|\b)", re.IGNORECASE)
_URGENT = re.compile(r"\b(urgent|immediately|act now|final warning)\b", re.IGNORECASE)


def mask_sensitive(text: str) -> str:
    masked = _AUTH_URL.sub("[REDACTED AUTH LINK]", text)
    masked = _OTP.sub(lambda match: f"{match.group(1)} [REDACTED CODE]", masked)
    masked = _ACCOUNT.sub(lambda match: f"{match.group(1)} [REDACTED ACCOUNT]", masked)
    masked = _CARD.sub("[REDACTED FINANCIAL IDENTIFIER]", masked)
    return masked


def detect_signals(message: ParsedMessage) -> SafetySignals:
    combined = f"{message.subject}\n{message.text}"
    urgent = bool(_URGENT.search(combined))
    ip_link = bool(_IP_LINK.search(combined))
    reasons: list[str] = []
    if urgent:
        reasons.append("message uses urgent language")
    if ip_link:
        reasons.append("link uses an IP address")
    return SafetySignals(
        has_urgent_language=urgent,
        has_ip_address_link=ip_link,
        reasons=tuple(reasons),
    )
