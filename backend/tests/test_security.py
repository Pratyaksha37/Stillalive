import pytest
from cryptography.exceptions import InvalidTag

from stillalive.security.crypto import LocalKeyWrapper, generate_master_key, open_sealed, seal
from stillalive.security.passwords import (
    hash_password,
    new_totp_secret,
    totp_code,
    verify_password,
    verify_totp,
)


def test_envelope_round_trip_uses_fresh_data_keys():
    wrapper = LocalKeyWrapper(generate_master_key())
    a = seal({"api_key": "rnd_secret"}, wrapper)
    b = seal({"api_key": "rnd_secret"}, wrapper)
    assert a.wrapped_key != b.wrapped_key
    assert b"rnd_secret" not in a.ciphertext
    assert open_sealed(a.ciphertext, a.wrapped_key, wrapper) == {"api_key": "rnd_secret"}


def test_wrong_master_key_cannot_open():
    sealed = seal({"k": "v"}, LocalKeyWrapper(generate_master_key()))
    with pytest.raises(InvalidTag):
        open_sealed(sealed.ciphertext, sealed.wrapped_key, LocalKeyWrapper(generate_master_key()))


def test_password_hashing():
    stored = hash_password("long enough password")
    assert verify_password("long enough password", stored)
    assert not verify_password("wrong", stored)


def test_totp_rfc6238_vector():
    # RFC 6238 test secret "12345678901234567890" at T=59 -> 94287082 (8 digits).
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert totp_code(secret, at=59, digits=8) == "94287082"


def test_totp_verify_window():
    secret = new_totp_secret()
    assert verify_totp(secret, totp_code(secret, at=1_000_000), at=1_000_000 + 25)
    assert not verify_totp(secret, totp_code(secret, at=1_000_000), at=1_000_000 + 120)
