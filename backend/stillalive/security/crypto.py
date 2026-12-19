"""Envelope encryption for provider credentials.

Each credential is encrypted with its own random data key (AES-256-GCM). The data key is
then wrapped by a master key: either a local key from the environment, or an AWS KMS key
that never leaves the KMS. Only the ciphertext and the wrapped data key are stored.
"""

import base64
import json
import os
from dataclasses import dataclass
from typing import Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from stillalive.config import get_settings

_NONCE = 12


class KeyWrapper(Protocol):
    def wrap(self, data_key: bytes) -> bytes: ...
    def unwrap(self, wrapped: bytes) -> bytes: ...


class LocalKeyWrapper:
    """Wraps data keys with a 256-bit master key (base64 in STILLALIVE_MASTER_KEY)."""

    def __init__(self, master_key_b64: str):
        if not master_key_b64:
            raise RuntimeError("STILLALIVE_MASTER_KEY is not set")
        key = base64.urlsafe_b64decode(master_key_b64)
        if len(key) != 32:
            raise RuntimeError("STILLALIVE_MASTER_KEY must decode to 32 bytes")
        self._aead = AESGCM(key)

    def wrap(self, data_key: bytes) -> bytes:
        nonce = os.urandom(_NONCE)
        return nonce + self._aead.encrypt(nonce, data_key, b"stillalive-dek")

    def unwrap(self, wrapped: bytes) -> bytes:
        return self._aead.decrypt(wrapped[:_NONCE], wrapped[_NONCE:], b"stillalive-dek")


class KmsKeyWrapper:
    def __init__(self, key_id: str):
        import boto3  # optional dependency: pip install stillalive[kms]

        self._client = boto3.client("kms")
        self._key_id = key_id

    def wrap(self, data_key: bytes) -> bytes:
        return self._client.encrypt(KeyId=self._key_id, Plaintext=data_key)["CiphertextBlob"]

    def unwrap(self, wrapped: bytes) -> bytes:
        return self._client.decrypt(CiphertextBlob=wrapped, KeyId=self._key_id)["Plaintext"]


def default_wrapper() -> KeyWrapper:
    s = get_settings()
    if s.secrets_backend == "aws-kms":
        return KmsKeyWrapper(s.kms_key_id)
    return LocalKeyWrapper(s.master_key)


@dataclass(frozen=True)
class Sealed:
    ciphertext: bytes
    wrapped_key: bytes


def seal(credential: dict, wrapper: KeyWrapper | None = None) -> Sealed:
    wrapper = wrapper or default_wrapper()
    data_key = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(_NONCE)
    plaintext = json.dumps(credential, separators=(",", ":")).encode()
    ciphertext = nonce + AESGCM(data_key).encrypt(nonce, plaintext, None)
    return Sealed(ciphertext=ciphertext, wrapped_key=wrapper.wrap(data_key))


def open_sealed(ciphertext: bytes, wrapped_key: bytes, wrapper: KeyWrapper | None = None) -> dict:
    wrapper = wrapper or default_wrapper()
    data_key = wrapper.unwrap(wrapped_key)
    plaintext = AESGCM(data_key).decrypt(ciphertext[:_NONCE], ciphertext[_NONCE:], None)
    return json.loads(plaintext)


def generate_master_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()
