import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from anveshak.core.common.ids import uuid7
from anveshak.core.tenancy.tokens import Claims, Keys, issue, load_keys, verify

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
SID = uuid7()
CURRENT = Ed25519PrivateKey.generate()
PREVIOUS = Ed25519PrivateKey.generate()
KEYS = Keys("k2", CURRENT, {"k2": CURRENT.public_key(), "k1": PREVIOUS.public_key()})


def claims(**changes) -> dict:
    payload = {"sid": str(SID), "iat": int(NOW.timestamp()), "exp": int(NOW.timestamp()) + 3600}
    payload.update(changes)
    return {k: v for k, v in payload.items() if v is not None}


def signed(payload: dict, key=CURRENT, kid: str = "k2") -> str:
    return jwt.encode(payload, key, algorithm="EdDSA", headers={"kid": kid})


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def test_an_issued_token_verifies():
    token, expires = issue(SID, NOW, NOW, KEYS)

    assert verify(token, NOW, KEYS) == Claims(sid=SID, iat=NOW, exp=NOW + timedelta(days=30))
    assert expires == NOW + timedelta(days=30)
    assert jwt.get_unverified_header(token) == {"alg": "EdDSA", "kid": "k2", "typ": "JWT"}


@pytest.mark.parametrize("part", [0, 1, 2])
def test_a_changed_character_is_refused(part):
    parts = signed(claims()).split(".")
    middle = len(parts[part]) // 2
    swapped = "A" if parts[part][middle] != "A" else "B"
    parts[part] = parts[part][:middle] + swapped + parts[part][middle + 1 :]

    assert verify(".".join(parts), NOW, KEYS) is None


def test_an_unsigned_token_is_refused():
    token = jwt.encode(claims(), None, algorithm="none", headers={"kid": "k2"})

    assert verify(token, NOW, KEYS) is None


def test_a_token_signed_with_the_public_key_as_a_shared_secret_is_refused():
    public = CURRENT.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    head = b64(json.dumps({"alg": "HS256", "kid": "k2", "typ": "JWT"}).encode())
    body = f"{head}.{b64(json.dumps(claims()).encode())}"
    token = f"{body}.{b64(hmac.new(public, body.encode(), hashlib.sha256).digest())}"

    assert verify(token, NOW, KEYS) is None


def test_the_previous_key_is_still_accepted_and_an_unknown_one_is_not():
    assert verify(signed(claims(), PREVIOUS, "k1"), NOW, KEYS) is not None
    assert verify(signed(claims(), PREVIOUS, "k0"), NOW, KEYS) is None
    assert verify(signed(claims(), PREVIOUS, "k2"), NOW, KEYS) is None
    assert verify(jwt.encode(claims(), CURRENT, algorithm="EdDSA"), NOW, KEYS) is None


@pytest.mark.parametrize("name", ["sid", "iat", "exp"])
def test_a_missing_claim_is_refused(name):
    assert verify(signed(claims(**{name: None})), NOW, KEYS) is None


@pytest.mark.parametrize(
    "changes", [{"sid": "not-a-uuid"}, {"sid": 7}, {"exp": "tomorrow"}, {"iat": []}, {"exp": 10**30}]
)
def test_claims_of_the_wrong_kind_are_refused(changes):
    assert verify(signed(claims(**changes)), NOW, KEYS) is None


@pytest.mark.parametrize("token", ["", "a", "a.b.c", "....", "é.é.é"])
def test_rubbish_is_refused(token):
    assert verify(token, NOW, KEYS) is None


@pytest.mark.parametrize("seconds, accepted", [(20, True), (40, False)])
def test_thirty_seconds_of_clock_skew_are_allowed(seconds, accepted):
    just_expired = signed(claims(exp=int(NOW.timestamp()) - seconds))
    from_a_fast_clock = signed(claims(iat=int(NOW.timestamp()) + seconds))

    assert (verify(just_expired, NOW, KEYS) is not None) is accepted
    assert (verify(from_a_fast_clock, NOW, KEYS) is not None) is accepted


def test_expiry_never_passes_ninety_days_after_the_session_was_born():
    born = NOW - timedelta(days=80)

    token, expires = issue(SID, NOW, born, KEYS)

    assert expires == born + timedelta(days=90)
    assert verify(token, born + timedelta(days=91), KEYS) is None


def private_b64(key: Ed25519PrivateKey) -> str:
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return base64.b64encode(pem).decode()


def public_b64(key: Ed25519PrivateKey) -> str:
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.b64encode(pem).decode()


def test_keys_are_loaded_from_configuration_with_the_previous_one_during_rotation():
    keys = load_keys(private_b64(CURRENT), "k2", public_b64(PREVIOUS), "k1")

    token, _ = issue(SID, NOW, NOW, keys)
    assert verify(token, NOW, keys) is not None
    assert verify(signed(claims(), PREVIOUS, "k1"), NOW, keys) is not None
    assert set(load_keys(private_b64(CURRENT), "k2").public) == {"k2"}


def test_a_key_of_another_type_is_refused_at_start():
    rsa_pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )

    with pytest.raises(TypeError, match="Ed25519"):
        load_keys(base64.b64encode(rsa_pem).decode(), "k2")


@pytest.mark.parametrize(
    "previous_public, previous_kid",
    [(PREVIOUS, "k2"), (PREVIOUS, ""), (None, "k1")],
    ids=["same key id twice", "no key id", "no key"],
)
def test_half_a_rotation_is_refused_at_start(previous_public, previous_kid):
    public = public_b64(previous_public) if previous_public else ""

    with pytest.raises(ValueError, match="rotation"):
        load_keys(private_b64(CURRENT), "k2", public, previous_kid)
