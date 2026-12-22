"""Regression: context keyword (DOB) must not be emitted while its value is still held."""
import pytest

import gateway.providers  # noqa: F401  (import order: avoids secrets/providers cycle)
from gateway.contracts.policy import GuardrailPolicy
from gateway.core.pipeline import _StreamText
from gateway.guardrails.pii import find_pii_spans


@pytest.mark.parametrize("kw", ["DOB: ", "d.o.b. ", "born on "])
@pytest.mark.parametrize("step", [1, 3, 4])
def test_stream_dob_value_never_leaks(kw, step):
    st = _StreamText(GuardrailPolicy(tenant_id="x"), True, {}, {})
    text = "x" * 200 + " " + kw + "1990-01-02 " + "y" * 200
    out = ""
    for i in range(0, len(text), step):
        out += st.feed(text[i:i + step])[0]
    out += st.flush()[0]
    assert "1990-01-02" not in out


def test_dob_dotted_abbreviation_detected():
    assert find_pii_spans("d.o.b. 1990-01-02")
