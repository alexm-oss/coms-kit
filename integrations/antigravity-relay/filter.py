"""Source filter for relay briefs: refuse text that looks like it carries secrets or personal data.

It is deliberately generic and errs on the side of refusing. The relay and stage.py
pin this file by its sha256 (filter_sha256 in the config), so an edit here must be
followed by a new pin.

findings(text) returns a list of short reasons; an empty list means the text passed.
normalize(text) returns the text the relay actually sends, with escapes decoded and
look-alike characters folded, so the filter runs again on what the model will see.
"""
import html
import re
import unicodedata
import urllib.parse

CREDENTIAL_PATTERNS = (
    ("private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("cloud access key id", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("cloud API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("service token", re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}"
        r"|sk-[A-Za-z0-9_-]{20,}|glpat-[A-Za-z0-9_-]{20,})")),
    ("bearer token", re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{16,}", re.I)),
    ("signed web token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.")),
    ("secret assignment", re.compile(
        r"\b(?:password|passwd|pwd|passphrase|secret|client[_-]?secret|secret[_-]?key"
        r"|api[_-]?key|access[_-]?key|private[_-]?key|(?:access|auth|api|refresh|session)[_-]?token)"
        r"\s*[:=]\s*\S{4,}", re.I)),
    ("credentials in a URL", re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@")),
)

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PHONE_CANDIDATE = re.compile(r"(?<![\w])\+?\(?\d[\d ().-]{7,}\d(?![\w])")


def _phones(text):
    found = set()
    for match in PHONE_CANDIDATE.finditer(text):
        value = match.group(0)
        digits = re.sub(r"\D", "", value)
        # A phone number has 10 to 15 digits and is written with a separator or a leading +.
        if 10 <= len(digits) <= 15 and (value.startswith("+") or re.search(r"[ ().-]", value)):
            found.add(digits)
    return found


def findings(text):
    reasons = [name for name, pattern in CREDENTIAL_PATTERNS if pattern.search(text)]
    emails = {match.group(0).lower() for match in EMAIL.finditer(text)}
    if len(emails) >= 2:
        reasons.append("%d distinct email addresses" % len(emails))
    phones = _phones(text)
    if len(phones) >= 2:
        reasons.append("%d distinct phone numbers" % len(phones))
    return reasons


def normalize(text):
    """Decode escapes and fold look-alikes until the text stops changing (bounded)."""
    for _ in range(4):
        before = text
        text = html.unescape(text)
        text = urllib.parse.unquote(text)
        text = unicodedata.normalize("NFKC", text)
        if text == before:
            break
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for char in text:
        category = unicodedata.category(char)
        if category == "Cf":
            continue  # zero-width and other invisible format characters
        if category == "Cc" and char not in "\n\t":
            out.append(" ")
            continue
        out.append(char)
    return "".join(out).strip()
