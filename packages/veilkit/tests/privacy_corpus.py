"""Deterministic synthetic inputs. Tuples annotate sensitive fragments by hand."""

from collections.abc import Iterator
from dataclasses import dataclass

Fragment = str | tuple[str, str]

_CONTEXTS = (
    ("bare", "", ""),
    ("line_start", "", " (reviewed)"),
    ("line_end", "검토 완료: ", ""),
    ("parentheses", "(", ")"),
    ("brackets", "[", "]"),
    ("quotes", '"', '"'),
    ("curly_quotes", "“", "”"),
    ("cjk", "【", "】"),
    ("sentence", "Memo: ", "."),
    ("csv_field", 'field,"', '",end'),
    ("tsv_field", "field\t", "\tend"),
    ("lf", "header\n", "\nfooter"),
    ("crlf", "header\r\n", "\r\nfooter"),
    ("nbsp", "champ\u00a0", "\u00a0fin"),
    ("combining", "Re\u0301sume\u0301: ", " – fin"),
    ("emoji", "🧪🔎 ", " ✅"),
    ("rtl", "פריט «", "» סוף"),
    ("ideographic_space", "項目　", "　終了"),
    ("padded_code", "` ", " `"),
    ("list", "  • ", "\n  • next"),
)

# Literal checksum fixtures keep the oracle independent of runtime validators.
# Card suffixes follow "4" plus ten zeros; zero-prefix suffixes follow eleven zeros.
_CARD_SUFFIXES = (
    "00002", "00010", "00028", "00036", "00044", "00051", "00069", "00077",
    "00085", "00093", "00101", "00119", "00127", "00135", "00143", "00150",
    "00168", "00176", "00184", "00192",
)
_ZERO_PREFIX_SUFFIXES = (
    "00000", "00018", "00026", "00034", "00042", "00059", "00067", "00075",
    "00083", "00091", "00109", "00117", "00125", "00133", "00141", "00158",
    "00166", "00174", "00182", "00190",
)
_BUSINESS_SUFFIXES = (
    "00000", "00015", "00029", "00034", "00048", "00053", "00067", "00072",
    "00086", "00091", "00107", "00112", "00126", "00131", "00145", "00150",
    "00164", "00179", "00183", "00198",
)


def _wrong_check_digit(value: str) -> str:
    return value[:-1] + str((int(value[-1]) + 1) % 10)


def _specimens(n: int) -> Iterator[tuple[str, tuple[Fragment, ...]]]:
    letter = chr(ord("a") + n)
    email = ("EMAIL", f"sample.{n}+lab@example.test")
    ip = ("IP", f"192.0.2.{(0, 9, 10, 99, 100, 249, 250, 255)[n % 8]}")
    mobile = ("PHONE", f"010-0000-{n:04d}")
    passport = f"{'MSROD'[n % 5]}{n:08d}"
    account = f"12-34-{n:06d}"
    rrn_tail = f"{3 + n % 2}{n:06d}"
    biz = "000-00-" + _BUSINESS_SUFFIXES[n]
    card = "4" + "0" * 10 + _CARD_SUFFIXES[n]
    sep = ("-", ".", " ", "\t")[n % 4]
    card_sep = ("-", " ")[n % 2]
    area = ("02", "031", "042", "051", "061")[n % 5]

    yield "email", (email,)
    yield "email_apostrophe", (("EMAIL", f"o'case{letter}@sub.example.test"),)
    yield "rrn_leap_day", (("RRN", "000229-" + rrn_tail),)
    yield "rrn_invalid_date", (("010229-", "001300-", "000431-")[n % 3] + rrn_tail,)
    yield "business", (("BIZNO", biz),)
    yield "business_checksum", (_wrong_check_digit(biz),)
    yield "card_compact", (("CARD", card),)
    yield "card_grouped", (("CARD", card_sep.join(card[i:i + 4] for i in range(0, 16, 4))),)
    yield "card_checksum", (_wrong_check_digit(card),)
    # Checksum-valid, but no card network issues numbers starting with 0.
    yield "card_network_prefix", ("0" * 11 + _ZERO_PREFIX_SUFFIXES[n],)
    yield "mobile", (mobile,)
    yield "mobile_international", (("PHONE", f"+82{sep}10{sep}000{sep}{n:04d}"),)
    yield "landline", (("PHONE", f"({area}){sep}000{sep}{n:04d}"),)
    yield "landline_international", (("PHONE", f"+82 ({area[1:]}) 0000 {n:04d}"),)
    yield "account_ko", (("은행 ", "송금 ", "입금 ", "계좌 ")[n % 4], ("ACCOUNT", account))
    yield "account_window_edge", ("account" + " " * 17, ("ACCOUNT", account))
    yield "account_outside_window", ("account" + " " * 18 + account,)
    yield "passport_ko", ("여권 ", ("PASSPORT", passport))
    yield "passport_alphanumeric", ("Passport ", ("PASSPORT", f"M{n:03d}A{n:04d}"))
    yield "passport_outside_window", ("passport" + " " * 17 + passport,)
    yield "ip", (("IP", f"198.51.100.{n}"),)
    yield "ip_invalid_octet", (f"192.0.{256 + n}.1",)
    public_note = f"draft {letter} – 공개 메모"
    incomplete_email = f"sample{letter}@localhost"
    yield "public_or_incomplete_email", ((public_note, incomplete_email)[n % 2],)
    yield "repeated", (email, " | ", mobile, " | ", email)
    yield "mixed", (ip, " / ", email, "\n", mobile)
    yield "overlapping_ip_email", (("EMAIL", f"192.0.2.{n}@example.test"),)


@dataclass(frozen=True)
class Case:
    name: str
    parts: tuple[Fragment, ...]

    @property
    def text(self) -> str:
        return "".join(part if isinstance(part, str) else part[1] for part in self.parts)

    def spans(self) -> Iterator[tuple[int, int, str]]:
        offset = 0
        for part in self.parts:
            if isinstance(part, str):
                offset += len(part)
            else:
                kind, value = part
                yield offset, offset + len(value), kind
                offset += len(value)

    def masked(self, keyset_id: str, ordinals: dict[str, int]) -> str:
        output = []
        for part in self.parts:
            if isinstance(part, str):
                output.append(part)
            else:
                ordinal = ordinals.setdefault(part[1], len(ordinals) + 1)
                output.append(f"[[veilkit:{keyset_id}:{ordinal}]]")
        return "".join(output)


def corpus(*, full: bool = False) -> Iterator[Case]:
    for n in range(20):
        for index, (family, body) in enumerate(_specimens(n)):
            # Rotate contexts so each family covers every value and every context.
            contexts = _CONTEXTS if full else (_CONTEXTS[(n + index) % len(_CONTEXTS)],)
            for context, prefix, suffix in contexts:
                yield Case(f"{family}_{n:02d}_{context}", (prefix, *body, suffix))
