import pytest

from gateway.security.crypto import CryptoError, Keyring, decrypt, encrypt, mask_last4, set_keyring


@pytest.fixture(autouse=True)
def _ring():
    set_keyring(Keyring({"k1": "master-one"}, "k1"))
    yield
    set_keyring(None)


def test_roundtrip_and_prefix():
    t = encrypt("sk-secret-value", "ctx")
    assert t.startswith("gwe1.k1.") and "secret" not in t
    assert decrypt(t, "ctx") == "sk-secret-value"


def test_nonce_unique():
    assert encrypt("a", "x") != encrypt("a", "x")


def test_aad_binding():
    t = encrypt("v", "tenant:a")
    with pytest.raises(CryptoError):
        decrypt(t, "tenant:b")


def test_tamper_and_malformed():
    t = encrypt("v", "")
    with pytest.raises(CryptoError):
        decrypt(t[:-3] + "AAA", "")
    for bad in ("", "x.y", "gwe1.k1.", "gwe1.zz.AAAA"):
        with pytest.raises(CryptoError):
            decrypt(bad, "")


def test_rotation():
    old = Keyring({"k1": "master-one"}, "k1")
    tok = old.encrypt("payload", "a")
    new = Keyring({"k2": "master-two", "k1": "master-one"}, "k2")
    assert new.needs_rotation(tok)
    assert new.decrypt(tok, "a") == "payload"
    tok2 = new.reencrypt(tok, "a")
    assert tok2.startswith("gwe1.k2.") and not new.needs_rotation(tok2)
    with pytest.raises(CryptoError):
        Keyring({"k2": "master-two"}, "k2").decrypt(tok, "a")  # k1 retired


def test_errors_do_not_leak():
    try:
        decrypt(encrypt("topsecret", "a"), "b")
    except CryptoError as e:
        assert "topsecret" not in str(e) and "master" not in str(e)


def test_mask():
    assert mask_last4("sk-abcdef1234") == "****1234"
    assert mask_last4("short") == "****"
