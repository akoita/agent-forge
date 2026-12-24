"""Local signing keys for run evidence: ECDSA P-256 (default) and Ed25519.

Keys are PEM files: PKCS#8 for private keys, SubjectPublicKeyInfo for public
keys, the formats ``cosign generate-key-pair`` and ``openssl`` produce. An
ECDSA signature is DER-encoded over SHA-256, as cosign and in-toto expect.

A key id is the lowercase hex SHA-256 of the public key's DER
SubjectPublicKeyInfo. It is a hint for picking the key, never a trust decision.

Needs the ``evidence`` extra (``cryptography``).
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from agent_forge.evidence.statement import EvidenceError

if TYPE_CHECKING:
    from pathlib import Path

KeyAlgorithm = Literal["ecdsa-p256", "ed25519"]


def _crypto() -> Any:
    try:
        from cryptography.hazmat.primitives import serialization
    except ImportError as exc:  # pragma: no cover - depends on the install
        msg = (
            "Signing and verifying evidence needs the 'evidence' extra: "
            "pip install 'agent-forge[evidence]'"
        )
        raise EvidenceError(msg) from exc
    return serialization


class Signer(Protocol):
    """Anything that signs bytes and names its public key."""

    @property
    def keyid(self) -> str:
        """Return the hint that names the public key."""
        ...

    def sign(self, message: bytes) -> bytes:
        """Return a signature over *message*."""
        ...


def _keyid(public_key: Any) -> str:
    serialization = _crypto()
    der = public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(der).hexdigest()


def _algorithm(loaded: Any) -> KeyAlgorithm:
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519

    elliptic = (ec.EllipticCurvePrivateKey, ec.EllipticCurvePublicKey)
    edwards = (ed25519.Ed25519PrivateKey, ed25519.Ed25519PublicKey)
    if isinstance(loaded, elliptic):
        if not isinstance(loaded.curve, ec.SECP256R1):
            msg = f"Only the P-256 curve is supported, not {loaded.curve.name}."
            raise EvidenceError(msg)
        return "ecdsa-p256"
    if isinstance(loaded, edwards):
        return "ed25519"
    msg = "Only ECDSA P-256 and Ed25519 keys are supported."
    raise EvidenceError(msg)


@dataclass(frozen=True)
class PrivateKey:
    """A loaded private key that signs DSSE payloads."""

    key: Any
    algorithm: KeyAlgorithm
    keyid: str

    def sign(self, message: bytes) -> bytes:
        """Return a signature over *message*."""
        if self.algorithm == "ed25519":
            return bytes(self.key.sign(message))
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec

        return bytes(self.key.sign(message, ec.ECDSA(hashes.SHA256())))

    def public_key(self) -> PublicKey:
        """Return the matching public key."""
        public = self.key.public_key()
        return PublicKey(public, self.algorithm, self.keyid)


@dataclass(frozen=True)
class PublicKey:
    """A loaded public key that checks DSSE signatures."""

    key: Any
    algorithm: KeyAlgorithm
    keyid: str

    def verify(self, signature: bytes, message: bytes) -> bool:
        """Return whether *signature* is valid for *message* under this key."""
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec

        try:
            if self.algorithm == "ed25519":
                self.key.verify(signature, message)
            else:
                self.key.verify(signature, message, ec.ECDSA(hashes.SHA256()))
        except (InvalidSignature, ValueError):
            return False
        return True

    def to_pem(self) -> bytes:
        """Return the key as a SubjectPublicKeyInfo PEM."""
        serialization = _crypto()
        return bytes(
            self.key.public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )


def load_private_key(data: bytes, password: bytes | None = None) -> PrivateKey:
    """Load a PKCS#8 PEM private key.

    Raises:
        EvidenceError: The PEM is not a supported private key or the password is wrong.
    """
    serialization = _crypto()
    try:
        key = serialization.load_pem_private_key(data, password=password)
    except (ValueError, TypeError) as exc:
        msg = f"Cannot load the signing key: {exc}"
        raise EvidenceError(msg) from exc
    algorithm = _algorithm(key)
    return PrivateKey(key, algorithm, _keyid(key.public_key()))


def load_public_key(data: bytes) -> PublicKey:
    """Load a SubjectPublicKeyInfo PEM public key.

    Raises:
        EvidenceError: The PEM is not a supported public key.
    """
    serialization = _crypto()
    try:
        key = serialization.load_pem_public_key(data)
    except (ValueError, TypeError) as exc:
        msg = f"Cannot load the public key: {exc}"
        raise EvidenceError(msg) from exc
    return PublicKey(key, _algorithm(key), _keyid(key))


def load_private_key_file(path: Path, password_env: str = "") -> PrivateKey:
    """Load a private key file, reading its password from *password_env* when set."""
    password = os.environ.get(password_env) if password_env else None
    try:
        data = path.read_bytes()
    except OSError as exc:
        msg = f"Cannot read the signing key {path}: {exc.strerror}"
        raise EvidenceError(msg) from exc
    return load_private_key(data, password.encode("utf-8") if password else None)


def generate_private_key(algorithm: KeyAlgorithm = "ecdsa-p256") -> PrivateKey:
    """Return a new private key."""
    _crypto()
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519

    key: Any = (
        ed25519.Ed25519PrivateKey.generate()
        if algorithm == "ed25519"
        else ec.generate_private_key(ec.SECP256R1())
    )
    return PrivateKey(key, algorithm, _keyid(key.public_key()))


def private_key_pem(key: PrivateKey, password: bytes | None = None) -> bytes:
    """Return *key* as PKCS#8 PEM, encrypted when *password* is given."""
    serialization = _crypto()
    encryption: Any = (
        serialization.BestAvailableEncryption(password)
        if password
        else serialization.NoEncryption()
    )
    return bytes(
        key.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption
        )
    )
