"""Независимая верификация RFC 8032 Ed25519, W3C VC 2.0 `eddsa-jcs-2022` и `TrustedIssuerRegistry` (v1.14.0)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from hh_agent.domain.models import VerificationLevel
from hh_agent.safety.jcs_merkle import canonicalize_jcs
from hh_agent.safety.vc_eddsa_jcs import (
    W3C_VC_V2_CONTEXT,
    TrustedIssuer,
    TrustedIssuerRegistry,
    _eddsa_jcs_signing_input,
    did_key_to_public_key,
    ed25519_public_key_from_seed,
    ed25519_sign,
    ed25519_verify,
    encode_multibase_b58btc,
    generate_ed25519_seed,
    public_key_to_did_key,
    sign_vc_eddsa_jcs_2022,
    verify_vc_eddsa_jcs_2022,
)

FIXED_NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
_L = (1 << 252) + 27742317777372353535851937790883648493

# Официальные векторы RFC 8032 §7.1 (TEST 1, TEST 2, TEST 3, TEST SHA(abc))
_RFC8032_VECTORS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "TEST 1",
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "TEST 2",
        "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "TEST 3",
        "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
        "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
    (
        "TEST SHA(abc)",
        "833fe62409237b9d62ec77587520911e9a759cec1d19755b7da901b96dca3d42",
        "ec172b93ad5e563bf4932c70e1245034c35467ef2efd4d64ebf819683467e2bf",
        "ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a"
        "2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f",
        "dc2a4459e7369633a52b1bf277839a00201009a3efbf3ecb69bea2186c26b589"
        "09351fc9ac90b3ecfdfbc7c66431e0303dca179c138ac17ad9bef1177331a704",
    ),
)


@pytest.mark.parametrize(("name", "seed_hex", "pub_hex", "msg_hex", "sig_hex"), _RFC8032_VECTORS)
def test_rfc8032_section_7_1_vectors_byte_exact(
    name: str, seed_hex: str, pub_hex: str, msg_hex: str, sig_hex: str
) -> None:
    seed = bytes.fromhex(seed_hex)
    expected_pub = bytes.fromhex(pub_hex)
    msg = bytes.fromhex(msg_hex)
    expected_sig = bytes.fromhex(sig_hex)

    pub = ed25519_public_key_from_seed(seed)
    sig = ed25519_sign(seed, msg)

    assert pub == expected_pub, f"{name}: public key mismatch"
    assert sig == expected_sig, f"{name}: signature mismatch"
    assert ed25519_verify(pub, msg, sig) is True
    assert ed25519_verify(pub, msg + b"\x00", sig) is False


def test_ed25519_crosscheck_with_cryptography_100_random_messages() -> None:
    for i in range(100):
        seed = secrets.token_bytes(32)
        msg = secrets.token_bytes(i * 3 + 1)

        # Наше подписание -> проверка библиотекой cryptography
        our_pub = ed25519_public_key_from_seed(seed)
        our_sig = ed25519_sign(seed, msg)
        lib_pub = Ed25519PublicKey.from_public_bytes(our_pub)
        lib_pub.verify(our_sig, msg)
        with pytest.raises(InvalidSignature):
            lib_pub.verify(our_sig, msg + b"x")

        # Подписание библиотекой cryptography -> проверка нашей реализацией
        lib_sk = Ed25519PrivateKey.from_private_bytes(seed)
        lib_pub_raw = lib_sk.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        lib_sig = lib_sk.sign(msg)
        assert lib_pub_raw == our_pub
        assert lib_sig == our_sig
        assert ed25519_verify(lib_pub_raw, msg, lib_sig) is True
        assert ed25519_verify(lib_pub_raw, msg + b"x", lib_sig) is False


def test_ed25519_canonical_s_seed_csprng_and_small_order_rejection() -> None:
    # Генератор seed использует secrets.token_bytes(32)
    with patch("hh_agent.safety.vc_eddsa_jcs.secrets.token_bytes", return_value=b"\x42" * 32) as mocked:
        assert generate_ed25519_seed() == b"\x42" * 32
        mocked.assert_called_once_with(32)

    s1 = generate_ed25519_seed()
    s2 = generate_ed25519_seed()
    assert len(s1) == 32 and len(s2) == 32 and s1 != s2

    pub = ed25519_public_key_from_seed(s1)
    msg = b"hh-agent v1.14.0 canonical check"
    sig = ed25519_sign(s1, msg)
    assert ed25519_verify(pub, msg, sig) is True

    # Отклонение S == L и S == s + L
    r_part = sig[:32]
    s_eq_l = _L.to_bytes(32, "little")
    assert ed25519_verify(pub, msg, r_part + s_eq_l) is False
    s_plus_l = (int.from_bytes(sig[32:], "little") + _L).to_bytes(32, "little")
    assert ed25519_verify(pub, msg, r_part + s_plus_l) is False

    # Отклонение публичных ключей малого порядка (нейтральная точка и кручение порядка 2/4/8)
    for small_order_hex in (
        "0100000000000000000000000000000000000000000000000000000000000000",  # (0, 1) order 1
        "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",  # (0, -1) order 2
        "0000000000000000000000000000000000000000000000000000000000000000",  # order 4
        "0000000000000000000000000000000000000000000000000000000000000080",  # order 4
    ):
        assert ed25519_verify(bytes.fromhex(small_order_hex), msg, sig) is False


def test_did_key_multicodec_and_eddsa_jcs_2022_signing_order_and_registry_errors() -> None:
    seed = generate_ed25519_seed()
    pub = ed25519_public_key_from_seed(seed)
    did = public_key_to_did_key(pub)
    assert did.startswith("did:key:z6Mk")
    assert did_key_to_public_key(did) == pub

    # Неверный префикс multicodec (0xec01 вместо 0xed01) и неверная длина
    wrong_prefix_did = "did:key:" + encode_multibase_b58btc(b"\xec\x01" + pub)
    with pytest.raises(ValueError, match="0xed01"):
        did_key_to_public_key(wrong_prefix_did)
    with pytest.raises(ValueError, match="0xed01"):
        did_key_to_public_key("did:key:" + encode_multibase_b58btc(b"\xed\x01" + pub[:16]))
    with pytest.raises(ValueError, match="did:key"):
        did_key_to_public_key("did:web:example.org")

    # Порядок входа подписи W3C Data Integrity eddsa-jcs-2022: SHA256(JCS(options)) || SHA256(JCS(doc))
    doc = {
        "@context": [W3C_VC_V2_CONTEXT],
        "id": "urn:uuid:cred-v1140-001",
        "type": ["VerifiableCredential"],
        "issuer": did,
        "validFrom": (FIXED_NOW - timedelta(days=1)).isoformat(),
        "validUntil": (FIXED_NOW + timedelta(days=30)).isoformat(),
        "credentialSubject": {
            "id": "did:key:z6MkCandidatePlaceholder",
            "verificationLevel": VerificationLevel.HH_TEST.value,
            "skills": ["python", "postgresql"],
        },
    }
    opts = {
        "@context": W3C_VC_V2_CONTEXT,
        "type": "DataIntegrityProof",
        "cryptosuite": "eddsa-jcs-2022",
        "verificationMethod": f"{did}#keys-1",
        "created": FIXED_NOW.isoformat(),
        "proofPurpose": "assertionMethod",
    }
    expected_input = (
        hashlib.sha256(canonicalize_jcs(opts).encode("utf-8")).digest()
        + hashlib.sha256(canonicalize_jcs(doc).encode("utf-8")).digest()
    )
    assert _eddsa_jcs_signing_input(doc, opts) == expected_input

    # Запрет self_declared в TrustedIssuer
    with pytest.raises(ValueError, match="self_declared"):
        TrustedIssuer(
            issuer_did=did,
            display_name="Bad Issuer",
            public_key_32=pub,
            allowed_levels=frozenset({VerificationLevel.SELF_DECLARED}),
        )

    signed = sign_vc_eddsa_jcs_2022(doc, seed, created=FIXED_NOW)
    registry = TrustedIssuerRegistry(
        [
            TrustedIssuer(
                issuer_did=did,
                display_name="Verified Test Center",
                public_key_32=pub,
                allowed_levels=frozenset({VerificationLevel.HH_TEST}),
            )
        ]
    )

    assert verify_vc_eddsa_jcs_2022(signed, trusted_issuers=registry, now=FIXED_NOW).valid is True
    assert (
        verify_vc_eddsa_jcs_2022(signed, trusted_issuers=TrustedIssuerRegistry(), now=FIXED_NOW).reason_code
        == "UNTRUSTED_ISSUER"
    )
    assert (
        verify_vc_eddsa_jcs_2022(signed, trusted_issuers=registry, revoked_ids={"urn:uuid:cred-v1140-001"}, now=FIXED_NOW).reason_code
        == "CREDENTIAL_REVOKED"
    )
    assert (
        verify_vc_eddsa_jcs_2022(signed, trusted_issuers=registry, now=FIXED_NOW + timedelta(days=31)).reason_code
        == "CREDENTIAL_EXPIRED"
    )
    assert (
        verify_vc_eddsa_jcs_2022(signed, trusted_issuers=registry, now=FIXED_NOW - timedelta(days=2)).reason_code
        == "CREDENTIAL_NOT_YET_VALID"
    )
