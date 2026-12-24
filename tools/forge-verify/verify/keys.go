package verify

import (
	"context"
	"crypto"
	"crypto/ecdsa"
	"crypto/ed25519"
	"crypto/elliptic"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"encoding/pem"
	"errors"
	"fmt"

	"github.com/secure-systems-lab/go-securesystemslib/dsse"
)

// PublicKey is a trusted ECDSA P-256 or Ed25519 key that checks DSSE signatures.
// It implements dsse.Verifier.
type PublicKey struct {
	key   crypto.PublicKey
	keyID string
}

var _ dsse.Verifier = (*PublicKey)(nil)

// ParsePublicKey reads a SubjectPublicKeyInfo PEM, the format of
// `agent-forge evidence keygen` and `cosign generate-key-pair`.
func ParsePublicKey(data []byte) (*PublicKey, error) {
	block, _ := pem.Decode(data)
	if block == nil {
		return nil, errors.New("not a PEM file")
	}
	parsed, err := x509.ParsePKIXPublicKey(block.Bytes)
	if err != nil {
		return nil, fmt.Errorf("not a public key: %w", err)
	}
	switch k := parsed.(type) {
	case *ecdsa.PublicKey:
		if k.Curve != elliptic.P256() {
			return nil, fmt.Errorf("only the P-256 curve is supported, not %s", k.Curve.Params().Name)
		}
	case ed25519.PublicKey:
	default:
		return nil, errors.New("only ECDSA P-256 and Ed25519 keys are supported")
	}
	// Agent Forge key ids are hex SHA-256 of the DER SubjectPublicKeyInfo, the
	// as the Python signer computes. dsse.SHA256KeyID uses an SSH fingerprint form.
	der, err := x509.MarshalPKIXPublicKey(parsed)
	if err != nil {
		return nil, err
	}
	sum := sha256.Sum256(der)
	return &PublicKey{key: parsed, keyID: hex.EncodeToString(sum[:])}, nil
}

// Verify checks sig over data (the DSSE pre-authentication encoding).
func (p *PublicKey) Verify(_ context.Context, data, sig []byte) error {
	switch k := p.key.(type) {
	case *ecdsa.PublicKey:
		digest := sha256.Sum256(data)
		if ecdsa.VerifyASN1(k, digest[:], sig) {
			return nil
		}
	case ed25519.PublicKey:
		if ed25519.Verify(k, data, sig) {
			return nil
		}
	}
	return errors.New("invalid signature")
}

// KeyID is the lowercase hex SHA-256 of the key's DER SubjectPublicKeyInfo.
func (p *PublicKey) KeyID() (string, error) { return p.keyID, nil }

// Public returns the underlying key.
func (p *PublicKey) Public() crypto.PublicKey { return p.key }
