"""Deterministic SYNTHETIC labeled PII corpus. Every value is generated; none is a real person's data.

Each doc: {id, text, gold: [(type, start, end)], kind: "pos:<TYPE>" | "neg:<kind>", subtype}.
Credit-card numbers are random Luhn-valid digit strings (not issued accounts); e-mails use reserved
domains (.test/.invalid/.example); IBANs carry valid mod-97 check digits over random BBANs.
"""
from __future__ import annotations

import random
import string

TYPES = ["EMAIL", "PHONE", "SSN", "CREDIT_CARD", "IP", "IBAN", "AWS_KEY", "GENERIC_SECRET", "DOB"]
FIRST = "alex sam jordan taylor morgan casey riley jamie avery quinn robin drew kai noor mira omar lena ivan nia theo".split()
LAST = "smith jones brown garcia miller davis wilson moore clark lewis walker hall young king wright lopez hill".split()
DOMAINS = ["example.test", "mail.example", "corp.invalid", "widgets.test", "sample-org.example", "mx.example.test"]
CTX_BEFORE = [
    "Hi team, quick note:", "Customer wrote in earlier today.", "Please update the record for this contact.",
    "Following up on the ticket,", "For the onboarding form we collected", "The support agent pasted the line below.",
    "Forwarding as requested.", "Meeting notes from the call:", "Reminder for the finance desk,", "Draft reply:",
    "Log excerpt from the batch job:", "As discussed with the vendor,", "Here is what the user entered:",
]
CTX_AFTER = [
    "Let me know if that works.", "Thanks, and sorry for the long thread.", "Nothing else is needed on our side.",
    "Please confirm by end of day.", "We will review it next sprint.", "Ping me if anything looks off.",
    "The rest of the paragraph is unrelated to this.", "Closing the loop on Monday.", "No further action required.",
]


def luhn_complete(prefix: str, length: int, r: random.Random) -> str:
    body = prefix + "".join(r.choice(string.digits) for _ in range(length - len(prefix) - 1))
    s = 0
    for i, ch in enumerate(reversed(body)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        s += d
    return body + str((10 - s % 10) % 10)


def luhn_valid(num: str) -> bool:
    s = 0
    for i, ch in enumerate(reversed(num)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        s += d
    return s % 10 == 0


def iban_make(country: str, bban: str) -> str:
    rearr = bban + country + "00"
    n = "".join(str(int(c, 36)) for c in rearr)
    check = 98 - int(n) % 97
    return f"{country}{check:02d}{bban}"


def _group(s: str, n: int, sep: str) -> str:
    return sep.join(s[i:i + n] for i in range(0, len(s), n))


def gen_value(t: str, r: random.Random) -> tuple[str, str, str | None]:
    """-> (value, subtype, prefix_keyword_for_context). Gold span is the value."""
    if t == "EMAIL":
        f, l = r.choice(FIRST), r.choice(LAST)
        style = r.choice(["dot", "plain", "digits", "plus"])
        user = {"dot": f"{f}.{l}", "plain": f"{f}{l}", "digits": f"{f}{r.randint(1, 9999)}",
                "plus": f"{f}+{r.choice(['news', 'billing', 'ops'])}"}[style]
        return f"{user}@{r.choice(DOMAINS)}", style, None
    if t == "PHONE":
        a, b, c = r.randint(201, 989), r.randint(200, 999), r.randint(0, 9999)
        kind = r.choices(["paren", "dash", "dot", "plus1", "plain", "intl"], [3, 3, 2, 2, 1, 2])[0]
        if kind == "paren":
            return f"({a}) {b}-{c:04d}", "nanp", None
        if kind == "dash":
            return f"{a}-{b}-{c:04d}", "nanp", None
        if kind == "dot":
            return f"{a}.{b}.{c:04d}", "nanp", None
        if kind == "plus1":
            return f"+1 {a} {b} {c:04d}", "nanp", None
        if kind == "plain":
            return f"{a}{b}{c:04d}", "nanp-bare", None
        return r.choice([f"+44 7{r.randint(100, 999)} {r.randint(100000, 999999)}",
                         f"+49 {r.randint(150, 179)} {r.randint(1000000, 9999999)}",
                         f"+33 6 {r.randint(10, 99)} {r.randint(10, 99)} {r.randint(10, 99)} {r.randint(10, 99)}"]), "international", None
    if t == "SSN":
        a = r.choice([x for x in range(1, 900) if x not in (666,)])
        b, c = r.randint(1, 99), r.randint(1, 9999)
        if r.random() < 0.1:
            return f"{a:03d} {b:02d} {c:04d}", "spaced", None
        return f"{a:03d}-{b:02d}-{c:04d}", "dashed", None
    if t == "CREDIT_CARD":
        brand = r.choice(["visa", "mc", "amex", "disc"])
        if brand == "visa":
            n = luhn_complete("4", 16, r)
        elif brand == "mc":
            n = luhn_complete(str(r.randint(51, 55)), 16, r)
        elif brand == "amex":
            n = luhn_complete(r.choice(["34", "37"]), 15, r)
        else:
            n = luhn_complete("6011", 16, r)
        fmt = r.choice(["plain", "space", "dash"])
        if fmt == "plain":
            return n, brand + "-plain", None
        sep = " " if fmt == "space" else "-"
        if brand == "amex":
            return f"{n[:4]}{sep}{n[4:10]}{sep}{n[10:]}", brand + "-" + fmt, None
        return _group(n, 4, sep), brand + "-" + fmt, None
    if t == "IP":
        if r.random() < 0.12:
            return ":".join(f"{r.randint(0, 65535):x}" for _ in range(8)), "ipv6", None
        return ".".join(str(r.randint(1, 254)) for _ in range(4)), "ipv4", None
    if t == "IBAN":
        cc = r.choice(["DE", "GB", "FR", "ES", "IT", "NL"])
        if cc == "DE":
            b = "".join(r.choice(string.digits) for _ in range(18))
        elif cc == "GB":
            b = "".join(r.choice(string.ascii_uppercase) for _ in range(4)) + "".join(r.choice(string.digits) for _ in range(14))
        elif cc == "FR":
            b = "".join(r.choice(string.digits) for _ in range(10)) + "".join(r.choice(string.ascii_uppercase + string.digits) for _ in range(11)) + str(r.randint(10, 99))
        elif cc == "ES":
            b = "".join(r.choice(string.digits) for _ in range(20))
        elif cc == "IT":
            b = r.choice(string.ascii_uppercase) + "".join(r.choice(string.digits) for _ in range(10)) + "".join(r.choice(string.ascii_uppercase + string.digits) for _ in range(12))
        else:
            b = "".join(r.choice(string.ascii_uppercase) for _ in range(4)) + "".join(r.choice(string.digits) for _ in range(10))
        iban = iban_make(cc, b)
        return (_group(iban, 4, " ") if r.random() < 0.5 else iban), cc, None
    if t == "AWS_KEY":
        pre = r.choice(["AKIA", "ASIA"])
        return pre + "".join(r.choice(string.ascii_uppercase + string.digits) for _ in range(16)), pre, None
    if t == "GENERIC_SECRET":
        k = r.choice(["sk", "ghp", "xoxb", "bearer"])
        al = string.ascii_letters + string.digits
        if k == "sk":
            return "sk-" + "".join(r.choice(al) for _ in range(r.randint(24, 48))), "sk", None
        if k == "ghp":
            return "ghp_" + "".join(r.choice(al) for _ in range(36)), "ghp", None
        if k == "xoxb":
            return "xoxb-" + "-".join("".join(r.choice(string.digits) for _ in range(n)) for n in (12, 12)) + "-" + "".join(r.choice(al) for _ in range(24)), "xoxb", None
        return "Bearer " + "".join(r.choice(al + "._-") for _ in range(r.randint(28, 50))), "bearer", None
    if t == "DOB":
        y, m, d = r.randint(1940, 2008), r.randint(1, 12), r.randint(1, 28)
        mon = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"][m - 1]
        form = r.choice(["iso", "us", "long", "dmy"])
        if form == "iso":
            return f"{y}-{m:02d}-{d:02d}", form, r.choice(["DOB:", "dob", "date of birth:", "birth date"])
        if form == "us":
            return f"{m:02d}/{d:02d}/{y}", form, r.choice(["DOB:", "date of birth", "Birthdate:"])
        if form == "long":
            return f"{mon} {d}, {y}", form, r.choice(["born on", "DOB", "date of birth:"])
        return f"{d} {mon[:3]} {y}", form, r.choice(["d.o.b.", "DOB:", "born"])
    raise ValueError(t)


def make_positive(t: str, i: int, seed: int = 0) -> dict:
    r = random.Random(f"pos|{t}|{i}|{seed}")
    v, sub, kw = gen_value(t, r)
    before, after = r.choice(CTX_BEFORE), r.choice(CTX_AFTER)
    mid_pre = (kw + " ") if kw else r.choice(["", "", "value: ", "see ", "-> "])
    if t == "GENERIC_SECRET" and v.startswith("Bearer "):
        mid_pre = "Authorization header: "
    prefix = f"{before} {mid_pre}"
    text = f"{prefix}{v}. {after}"
    s = len(prefix)
    return {"id": f"pos-{t}-{i}", "text": text, "gold": [(t, s, s + len(v))], "kind": f"pos:{t}", "subtype": sub, "value": v}


def _hex(r, n):
    return "".join(r.choice("0123456789abcdef") for _ in range(n))


NEG_KINDS = ["order_number", "version_string", "plain_date", "hex_id", "luhn_invalid_digits", "tracking_number",
             "uuid", "unix_timestamp", "money_amounts", "prose"]


def make_negative(kind: str, i: int, seed: int = 0) -> dict:
    r = random.Random(f"neg|{kind}|{i}|{seed}")
    before, after = r.choice(CTX_BEFORE), r.choice(CTX_AFTER)
    if kind == "order_number":
        v = r.choice([f"ORD-{r.randint(2019, 2026)}-{r.randint(100000, 999999)}", f"#{r.randint(10**9, 10**10 - 1)}",
                      f"INV{r.randint(10**7, 10**8 - 1)}", f"PO-{r.randint(1000, 9999)}-{r.randint(1000, 9999)}"])
    elif kind == "version_string":
        v = r.choice([f"v{r.randint(0, 9)}.{r.randint(0, 30)}.{r.randint(0, 99)}",
                      f"{r.randint(1, 9)}.{r.randint(0, 20)}.{r.randint(0, 20)}.{r.randint(0, 20)}",
                      f"release-{r.randint(1, 9)}.{r.randint(0, 20)}.{r.randint(0, 99)}-rc{r.randint(1, 5)}"])
    elif kind == "plain_date":
        v = r.choice([f"{r.randint(2020, 2026)}-{r.randint(1, 12):02d}-{r.randint(1, 28):02d}",
                      f"{r.randint(1, 12)}/{r.randint(1, 28)}/{r.randint(2020, 2026)}",
                      f"{r.randint(1, 28)} Mar {r.randint(2020, 2026)}"])
    elif kind == "hex_id":
        v = r.choice([_hex(r, 40), _hex(r, 32), "0x" + _hex(r, 16), _hex(r, 64)])
    elif kind == "luhn_invalid_digits":
        while True:
            n = "".join(r.choice(string.digits) for _ in range(r.choice([13, 15, 16, 16, 16])))
            if not luhn_valid(n):
                break
        v = r.choice([n, _group(n, 4, " ")])
    elif kind == "tracking_number":
        v = r.choice([f"1Z{_hex(r, 16).upper()}", f"{r.randint(10**11, 10**12 - 1)}", f"TRK{r.randint(10**9, 10**10 - 1)}",
                      f"{r.randint(10**9, 10**10 - 1)}"])
    elif kind == "uuid":
        v = f"{_hex(r, 8)}-{_hex(r, 4)}-4{_hex(r, 3)}-a{_hex(r, 3)}-{_hex(r, 12)}"
    elif kind == "unix_timestamp":
        v = r.choice([str(r.randint(1_600_000_000, 1_790_000_000)), str(r.randint(1_600_000_000_000, 1_790_000_000_000))])
    elif kind == "money_amounts":
        v = r.choice([f"${r.randint(1, 99)},{r.randint(100, 999)}.{r.randint(10, 99)}", f"EUR {r.randint(10000, 999999)}.00",
                      f"{r.randint(100, 999)}-{r.randint(10, 99)}-{r.randint(1000, 9999)} units"])
    else:
        v = r.choice(["the quarterly roadmap review", "release notes for the dashboard", "a long running batch export",
                      "the staging cluster migration", "onboarding checklist for new hires"])
    text = f"{before} {r.choice(['ref', 'id', 'note', 'item', ''])} {v}. {after}".replace("  ", " ")
    return {"id": f"neg-{kind}-{i}", "text": text, "gold": [], "kind": f"neg:{kind}", "subtype": kind, "value": v}


FILLER = ("The team reviewed the planning documents and agreed that the next milestone depends on the integration work "
          "that is already under way. Several smaller tasks remain open, but none of them block the release. "
          "We will keep the status page updated and share a summary after the weekly sync. ")


def stream_doc(t: str, i: int, seed: int = 0) -> dict:
    """Longer text (>= ~500 chars) with one PII value at a varying position (for chunk-boundary tests)."""
    r = random.Random(f"stream|{t}|{i}|{seed}")
    v, sub, kw = gen_value(t, r)
    pre_len = r.randint(20, 330)
    pre = (FILLER * 3)[:pre_len]
    mid = (kw + " ") if kw else ("Authorization header: " if v.startswith("Bearer ") else "")
    post = (FILLER * 3)[r.randint(0, 40):][:r.randint(160, 330)]
    text = f"{pre}{mid}{v}. {post}"
    s = len(pre) + len(mid)
    return {"id": f"stream-{t}-{i}", "text": text, "gold": [(t, s, s + len(v))], "kind": f"pos:{t}", "subtype": sub, "value": v}
