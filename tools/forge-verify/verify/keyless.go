package verify

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/sigstore/sigstore-go/pkg/bundle"
	"github.com/sigstore/sigstore-go/pkg/root"
	sgverify "github.com/sigstore/sigstore-go/pkg/verify"
)

// BundleMediaTypePrefix starts the mediaType of every Sigstore bundle.
const BundleMediaTypePrefix = "application/vnd.dev.sigstore.bundle"

// KeylessPolicy pins who may have signed a keyless bundle.
type KeylessPolicy struct {
	// Issuer or IssuerRegexp: the OIDC issuer, such as https://token.actions.githubusercontent.com.
	Issuer, IssuerRegexp string
	// Identity or IdentityRegexp: the certificate subject, such as a workflow URL or an email.
	Identity, IdentityRegexp string
	// TrustedRoot is a trusted_root.json for offline use; nil fetches Sigstore's through TUF.
	TrustedRoot root.TrustedMaterial
}

// IsBundle reports whether data looks like a Sigstore bundle rather than a bare DSSE envelope.
func IsBundle(data []byte) bool {
	var probe struct {
		MediaType string `json:"mediaType"`
	}
	if err := json.Unmarshal(bytes.TrimSpace(data), &probe); err != nil {
		return false
	}
	return len(probe.MediaType) >= len(BundleMediaTypePrefix) &&
		probe.MediaType[:len(BundleMediaTypePrefix)] == BundleMediaTypePrefix
}

// ErrNoIdentity means a keyless bundle was given without an identity to pin.
var ErrNoIdentity = errors.New("keyless verification needs --certificate-oidc-issuer(-regexp) and --certificate-identity(-regexp)")

// Bundle verifies a Sigstore bundle that holds a DSSE envelope over a run report.
//
// The certificate chain, transparency-log entry and timestamps are checked by
// sigstore-go against the trusted root. The statement checks are the same as
// for a key-signed envelope.
func Bundle(data []byte, policy KeylessPolicy, opts Options) (Result, error) {
	s := &state{}
	if (policy.Issuer == "" && policy.IssuerRegexp == "") || (policy.Identity == "" && policy.IdentityRegexp == "") {
		return Result{}, ErrNoIdentity
	}
	identity, err := sgverify.NewShortCertificateIdentity(policy.Issuer, policy.IssuerRegexp, policy.Identity, policy.IdentityRegexp)
	if err != nil {
		return Result{}, err
	}
	var b bundle.Bundle
	if err := b.UnmarshalJSON(bytes.TrimSpace(data)); err != nil {
		return s.result(MalformedEnvelope, "not a valid Sigstore bundle: %v", err), nil
	}
	env := b.GetDsseEnvelope()
	if env == nil {
		return s.result(MalformedEnvelope, "the bundle holds no DSSE envelope"), nil
	}
	if env.GetPayloadType() != PayloadType {
		return s.result(WrongPayloadType, "payload type is %q", env.GetPayloadType()), nil
	}
	trusted := policy.TrustedRoot
	if trusted == nil {
		fetched, err := root.FetchTrustedRoot()
		if err != nil {
			return Result{}, fmt.Errorf("cannot fetch Sigstore's trusted root (pass --trusted-root to work offline): %w", err)
		}
		trusted = fetched
	}
	verifier, err := sgverify.NewVerifier(trusted,
		sgverify.WithSignedCertificateTimestamps(1),
		sgverify.WithTransparencyLog(1),
		sgverify.WithObserverTimestamps(1))
	if err != nil {
		return Result{}, err
	}
	res, err := verifier.Verify(&b, sgverify.NewPolicy(sgverify.WithoutArtifactUnsafe(), sgverify.WithCertificateIdentity(identity)))
	if err != nil {
		return s.result(NoValidSignature, "%v", err), nil
	}
	if res.Signature != nil && res.Signature.Certificate != nil {
		s.identity = &Identity{Issuer: res.Signature.Certificate.Issuer, Subject: res.Signature.Certificate.SubjectAlternativeName}
	}
	return checkPayload(s, env.GetPayload(), opts), nil
}
