import pytest

from gateway.contracts.chat import ChatMessage, ContentPart
from gateway.contracts.errors import GatewayError
from gateway.guardrails.pii import (
    PiiBlocked,
    redact_messages,
    redact_text,
    restore_pii,
)

POSITIVE = [
    ("EMAIL", "mail me at john.doe+x@example.co.uk now", "john.doe+x@example.co.uk"),
    ("PHONE", "call (415) 555-2671 today", "(415) 555-2671"),
    ("PHONE", "call +1 415-555-2671 today", "+1 415-555-2671"),
    ("SSN", "ssn 123-45-6789 ok", "123-45-6789"),
    ("CREDIT_CARD", "card 4111 1111 1111 1111 exp", "4111 1111 1111 1111"),
    ("CREDIT_CARD", "card 4111-1111-1111-1111", "4111-1111-1111-1111"),
    ("IP", "host 192.168.1.10 up", "192.168.1.10"),
    ("IBAN", "iban GB82 WEST 1234 5698 7654 32 pls", "GB82 WEST 1234 5698 7654 32"),
    ("IBAN", "iban DE89370400440532013000", "DE89370400440532013000"),
    ("AWS_KEY", "key AKIAIOSFODNN7EXAMPLE end", "AKIAIOSFODNN7EXAMPLE"),
    ("GENERIC_SECRET", "k=sk-" + "a" * 30, "sk-" + "a" * 30),
    ("GENERIC_SECRET", "t ghp_" + "a" * 36, "ghp_" + "a" * 36),
    ("GENERIC_SECRET", "Authorization: Bearer " + "b" * 30, "Bearer " + "b" * 30),
    ("DOB", "DOB: 1990-04-12", "1990-04-12"),
    ("DOB", "born on March 3, 1985", "March 3, 1985"),
]

NEGATIVE = [
    "order number 1234567890 shipped",
    "released on 2024-01-15 as version 1.2.3",
    "version 10.2.3.4.5 build",
    "card 4111 1111 1111 1112",  # bad Luhn
    "iban GB82 WEST 1234 5698 7654 33",  # bad mod97
    "ssn 000-12-3456 and 666-12-3456",
    "ip 999.999.999.999",
    "contact user@ without domain",
    "the year 1990-04-12 was fine",  # date without DOB context
    "sk-short",
    "1111111111111111",  # repeated digits
]


@pytest.mark.parametrize(("typ", "text", "value"), POSITIVE)
def test_detects(typ, text, value):
    res = redact_text(text)
    assert [f.type for f in res.findings] == [typ]
    assert value not in res.text
    assert res.mapping[res.findings[0].placeholder] == value
    f = res.findings[0]
    assert res.text[f.start : f.end] == f.placeholder


@pytest.mark.parametrize("text", NEGATIVE)
def test_no_false_positive(text):
    res = redact_text(text)
    assert res.findings == []
    assert res.text == text


def test_types_filter():
    res = redact_text("a@b.com 192.168.0.1", types=["IP"])
    assert [f.type for f in res.findings] == ["IP"]
    assert "a@b.com" in res.text


def test_stable_placeholders_with_state():
    state: dict = {}
    r1 = redact_text("a@b.com and c@d.com", state=state)
    r2 = redact_text("again a@b.com", state=state)
    assert r1.text == "[EMAIL_1] and [EMAIL_2]"
    assert r2.text == "again [EMAIL_1]"


def test_stable_placeholders_within_text():
    assert redact_text("a@b.com a@b.com").text == "[EMAIL_1] [EMAIL_1]"


def test_restore_round_trip():
    msgs = [ChatMessage(role="user", content="mail a@b.com, ssn 123-45-6789, again a@b.com")]
    out, counts, mapping = redact_messages(msgs, "redact_restore")
    assert counts == {"EMAIL": 2, "SSN": 1}
    assert restore_pii(out[0].content, mapping) == msgs[0].content


def test_restore_unknown_placeholder_untouched():
    assert restore_pii("[EMAIL_9] x", {"[EMAIL_1]": "a"}) == "[EMAIL_9] x"


def test_redact_mode_returns_no_mapping():
    _, counts, mapping = redact_messages([{"role": "user", "content": "a@b.com"}], "redact")
    assert counts == {"EMAIL": 1}
    assert mapping == {}


def test_off_mode_passthrough():
    msgs = [{"role": "user", "content": "a@b.com"}]
    out, counts, mapping = redact_messages(msgs, "off")
    assert out == msgs and counts == {} and mapping == {}


def test_block_mode_raises():
    with pytest.raises(PiiBlocked) as ei:
        redact_messages([ChatMessage(role="user", content="a@b.com")], "block")
    assert isinstance(ei.value, GatewayError)
    assert ei.value.code == "pii_blocked" and ei.value.status == 400
    assert "a@b.com" not in ei.value.message


def test_block_mode_clean_passes():
    out, counts, _ = redact_messages([ChatMessage(role="user", content="hello")], "block")
    assert counts == {} and out[0].content == "hello"


def test_multipart_content():
    msg = ChatMessage(
        role="user",
        content=[
            ContentPart(type="text", text="mail a@b.com"),
            ContentPart(type="image_url", image_url={"url": "http://x/a@b.com.png"}),
        ],
    )
    out, counts, _ = redact_messages([msg], "redact")
    assert out[0].content[0].text == "mail [EMAIL_1]"
    assert out[0].content[1].image_url == {"url": "http://x/a@b.com.png"}
    assert counts == {"EMAIL": 1}


def test_dict_messages_and_tool_calls():
    msgs = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "1", "type": "function",
                 "function": {"name": "f", "arguments": '{"e": "a@b.com"}'}}
            ],
        }
    ]
    out, counts, _ = redact_messages(msgs, "redact")
    assert "[EMAIL_1]" in out[0]["tool_calls"][0]["function"]["arguments"]
    assert counts == {"EMAIL": 1}


def test_inputs_not_mutated():
    msg = ChatMessage(
        role="user", content=[ContentPart(type="text", text="a@b.com")]
    )
    dmsg = {"role": "user", "content": [{"type": "text", "text": "a@b.com"}]}
    msgs = [msg, dmsg]
    snap = (msg.model_dump(), repr(dmsg))
    out, _, _ = redact_messages(msgs, "redact_restore")
    assert (msg.model_dump(), repr(dmsg)) == snap
    assert out[0] is not msg and out[1] is not dmsg
    assert msgs[0] is msg


def test_overlap_prefers_specific():
    # an email containing digits shouldn't also yield a phone
    res = redact_text("415-555-2671@example.com")
    assert [f.type for f in res.findings] == ["EMAIL"]
