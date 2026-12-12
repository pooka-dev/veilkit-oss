"""Extract mailbox and IPv6 spans without changing source spelling."""

import re
from collections.abc import Iterator
from ipaddress import IPv6Address
from unicodedata import category

_ASCII_ATOM = frozenset("!#$%&'*+/=?^_`{|}~-")
_ASCII_LOCAL_CHARS = re.escape("".join(sorted(_ASCII_ATOM))) + "A-Za-z0-9"
_ASCII_LOCAL_RUN = re.compile(rf"[{_ASCII_LOCAL_CHARS}.]+")
_ASCII_LOCAL = re.compile(rf"[{_ASCII_LOCAL_CHARS}]+(?:\.[{_ASCII_LOCAL_CHARS}]+)*")
_ASCII_DOMAIN_RUN = re.compile(r"[a-zA-Z0-9_.-]{1,255}")
_ASCII_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
_ASCII_DOMAIN = re.compile(rf"(?:{_ASCII_LABEL}\.)+(?:[a-zA-Z]{{2,63}}|(?i:xn--)[a-zA-Z0-9-]{{0,58}}[a-zA-Z0-9])")
_CONTACT_LABELS = ("이메일", "연락처", "문의", "메일", "주소")
_KOREAN_SUFFIX = re.compile(r"(?<=\.)(?:[a-zA-Z]{2,}|xn--[a-zA-Z0-9-]+)(?=[\uac00-\ud7a3])", re.IGNORECASE)
_IP_CHARS = frozenset("0123456789abcdefABCDEF:.")
_IPV6_HINT = re.compile(r":[a-fA-F0-9]{0,4}:")
_IP_LABEL = re.compile(r"(?<!\w)(?:ip|ipv6|host|peer|address|src|dst)$", re.IGNORECASE)
_IPV6_ZONE = re.compile(r"%[a-zA-Z0-9_.-]{1,64}(?![\w.%-])")
_EUI64 = re.compile(r"(?:[0-9a-fA-F]{2}:){7}[0-9a-fA-F]{2}")


def _word(char: str) -> bool:
    return char.isalnum() or category(char).startswith("M")


def _atext(char: str) -> bool:
    return _word(char) or char in _ASCII_ATOM


def mailboxes(text: str, *, korean: bool = True) -> Iterator[tuple[int, int]]:
    """Find mailboxes. Korean text splits a leading contact label and a trailing particle."""
    if text.isascii():
        yield from _ascii_mailboxes(text)
        return
    at = text.find("@")
    while at != -1:
        start = at
        while start and at - start <= 66 and (_atext(text[start - 1]) or text[start - 1] == "."):
            start -= 1
        local = text[start:at].lstrip(".")
        start = at - len(local)
        if local and ".." not in local and not local.endswith(".") and _valid_local_boundary(text, start):
            if len(local.encode("utf-8")) <= 64:
                end = _domain_end(text, at + 1, korean=korean)
                if end is not None:
                    if korean and not local.isascii() and text[at + 1:end].isascii():
                        for label in _CONTACT_LABELS:
                            offset = len(label)
                            suffix = local[offset:]
                            if local.startswith(label) and suffix[:1].isalnum() and suffix.isascii():
                                start += offset
                                break
                    yield start, end
        at = text.find("@", at + 1)


def _ascii_mailboxes(text: str) -> Iterator[tuple[int, int]]:
    at = text.find("@")
    while at != -1:
        local_run = _ASCII_LOCAL_RUN.match(text[max(0, at - 67):at][::-1])
        domain_run = _ASCII_DOMAIN_RUN.match(text, at + 1)
        if local_run and domain_run and domain_run.end() - at <= 255:
            local = local_run[0].rstrip(".")
            start = at - len(local)
            domain = domain_run[0].rstrip(".")
            if (
                len(local) <= 64 and _ASCII_LOCAL.fullmatch(local)
                and _valid_local_boundary(text, start) and text[domain_run.end():domain_run.end() + 1] != "@"
                and _ASCII_DOMAIN.fullmatch(domain)
            ):
                yield start, at + 1 + len(domain)
        at = text.find("@", at + 1)


def _valid_local_boundary(text: str, start: int) -> bool:
    return not (
        (start > 0 and text[start - 1] == "@")
        or (start > 0 and text[start - 1] == "." and text[start - 2:start - 1] != ".")
    )


def _domain_end(text: str, start: int, *, korean: bool) -> int | None:
    end = start
    while end < len(text) and (_word(text[end]) or text[end] in "-._"):
        end += 1
        if end - start > 254:
            return None
    if end < len(text) and text[end] == "@":
        return None
    while end > start and text[end - 1] == ".":
        end -= 1
    domain = text[start:end]
    if korean and not domain.isascii():
        last_dot = domain.rfind(".")
        if last_dot > 0:
            suffix = _KOREAN_SUFFIX.match(domain, last_dot + 1)
            if suffix:
                end = start + suffix.end()
                domain = text[start:end]
    if domain.isascii():
        return end if _ASCII_DOMAIN.fullmatch(domain) else None
    labels = domain.split(".")
    tld = labels[-1]
    if len(labels) < 2 or not (
        (len(tld) >= 2 and tld[0].isalpha() and all(c.isalpha() or category(c).startswith("M") for c in tld))
        or (len(tld) > 4 and tld.isascii() and tld.lower().startswith("xn--"))
    ):
        return None
    for label in labels:
        if not label or not label[0].isalnum() or not _word(label[-1]):
            return None
        if len(label) > 63 or any(not (_word(c) or c == "-") for c in label):
            return None
    return end


def ipv6_addresses(text: str, *, include_zone: bool = False) -> Iterator[tuple[int, int]]:
    if not _IPV6_HINT.search(text):
        return
    colon = text.find(":")
    while colon != -1:
        start, end = colon, colon + 1
        while start and text[start - 1] in _IP_CHARS:
            start -= 1
        while end < len(text) and text[end] in _IP_CHARS:
            end += 1
        if _IP_LABEL.search(text, max(0, colon - 8), colon):
            start = colon + 1
        next_colon = text.find(":", end)
        stop = end
        while stop > colon and text[stop - 1] == ".":
            stop -= 1
        if (
            2 <= stop - start <= 45
            and (not start or not (_word(text[start - 1]) or text[start - 1] == "_"))
            and (stop != end or end == len(text) or not (_word(text[end]) or text[end] == "_"))
        ):
            address = text[start:stop]
            bracketed = start > 0 and text[start - 1] == "[" and text[stop:stop + 1] in ("]", "%")
            if (address != "::" or bracketed) and address.count(":") >= 2 and not _EUI64.fullmatch(address):
                try:
                    IPv6Address(address)
                except ValueError:
                    pass
                else:
                    zone = _IPV6_ZONE.match(text, stop) if include_zone else None
                    if zone is not None:
                        stop += len(zone[0].rstrip("."))
                    yield start, stop
        colon = next_colon
