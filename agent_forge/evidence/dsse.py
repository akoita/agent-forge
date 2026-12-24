"""DSSE v1 envelopes: pre-authentication encoding, JSON form, sign and verify.

Specification: https://github.com/secure-systems-lab/dsse/blob/v1.0.2/envelope.md
The JSON form uses standard base64 with padding, as the specification and
in-toto tooling do.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_forge.evidence.statement import EvidenceError

if TYPE_CHECKING:
    from agent_forge.evidence.keys import PublicKey, Signer

PAYLOAD_TYPE = "application/vnd.in-toto+json"


def pae(payload_type: str, payload: bytes) -> bytes:
    """Return the DSSE pre-authentication encoding that is actually signed."""
    kind = payload_type.encode("utf-8")
    return b"DSSEv1 %d %b %d %b" % (len(kind), kind, len(payload), payload)


@dataclass(frozen=True)
class EnvelopeSignature:
    """One signature over the envelope's PAE, with the signer's key id."""

    sig: bytes
    keyid: str = ""


@dataclass(frozen=True)
class Envelope:
    """A DSSE envelope: a typed payload and its signatures."""

    payload: bytes
    payload_type: str = PAYLOAD_TYPE
    signatures: tuple[EnvelopeSignature, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Return the envelope in its standard JSON shape."""
        return {
            "payload": base64.b64encode(self.payload).decode("ascii"),
            "payloadType": self.payload_type,
            "signatures": [
                {"keyid": s.keyid, "sig": base64.b64encode(s.sig).decode("ascii")}
                for s in self.signatures
            ],
        }

    def to_json(self) -> str:
        """Return the envelope as one line of JSON, the ``.intoto.jsonl`` convention."""
        return json.dumps(self.to_dict(), separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: object) -> Envelope:
        """Parse an envelope from its JSON shape.

        Raises:
            EvidenceError: A field is missing, has the wrong type or is not base64.
        """
        if not isinstance(data, dict):
            msg = "The envelope is not a JSON object."
            raise EvidenceError(msg)
        payload, payload_type, sigs = (
            data.get("payload"),
            data.get("payloadType"),
            data.get("signatures"),
        )
        if not isinstance(payload, str) or not isinstance(payload_type, str):
            msg = "The envelope needs a string payload and payloadType."
            raise EvidenceError(msg)
        if not isinstance(sigs, list):
            msg = "The envelope needs a signatures list."
            raise EvidenceError(msg)
        signatures: list[EnvelopeSignature] = []
        for entry in sigs:
            if not isinstance(entry, dict) or not isinstance(entry.get("sig"), str):
                msg = "Each envelope signature needs a string sig."
                raise EvidenceError(msg)
            keyid = entry.get("keyid", "")
            signatures.append(
                EnvelopeSignature(
                    sig=_b64decode(entry["sig"]), keyid=keyid if isinstance(keyid, str) else ""
                )
            )
        return cls(_b64decode(payload), payload_type, tuple(signatures))

    @classmethod
    def from_json(cls, text: str) -> Envelope:
        """Parse an envelope from JSON text (one object, or the first line of a ``.jsonl``)."""
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            msg = f"The envelope is not JSON: {exc}"
            raise EvidenceError(msg) from exc
        return cls.from_dict(data)


def _b64decode(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        msg = "The envelope holds a value that is not standard base64."
        raise EvidenceError(msg) from exc


def sign(payload: bytes, signer: Signer, payload_type: str = PAYLOAD_TYPE) -> Envelope:
    """Return an envelope over *payload* with one signature from *signer*."""
    signature = signer.sign(pae(payload_type, payload))
    return Envelope(payload, payload_type, (EnvelopeSignature(signature, signer.keyid),))


def verified_keyids(envelope: Envelope, keys: list[PublicKey]) -> list[str]:
    """Return the key ids of *keys* that produced a valid signature on *envelope*.

    A signature with a ``keyid`` is checked only against the key with that id,
    as go-securesystemslib and securesystemslib do; one without is checked
    against every key.
    """
    message = pae(envelope.payload_type, envelope.payload)
    found: list[str] = []
    for key in keys:
        if any(
            key.verify(s.sig, message)
            for s in envelope.signatures
            if not s.keyid or s.keyid == key.keyid
        ):
            found.append(key.keyid)
    return found
