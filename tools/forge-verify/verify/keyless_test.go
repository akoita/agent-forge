package verify

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/sigstore/sigstore-go/pkg/root"
)

// The bundle and trusted root are sigstore-go's examples (Apache-2.0): a real
// public-good bundle over sigstore-js's npm provenance. Its predicate is SLSA,
// so a correct verifier gets through every Sigstore check and then reports
// that the statement is not a run report.
func keylessFixture(t *testing.T) ([]byte, KeylessPolicy) {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "testdata", "sigstore-js-provenance.sigstore.json"))
	if err != nil {
		t.Fatal(err)
	}
	trusted, err := root.NewTrustedRootFromPath(filepath.Join("..", "testdata", "trusted-root-public-good.json"))
	if err != nil {
		t.Fatal(err)
	}
	return data, KeylessPolicy{
		Issuer:         "https://token.actions.githubusercontent.com",
		IdentityRegexp: "^https://github.com/sigstore/sigstore-js/",
		TrustedRoot:    trusted,
	}
}

func TestKeylessBundlePassesSigstoreChecks(t *testing.T) {
	data, policy := keylessFixture(t)
	if !IsBundle(data) {
		t.Fatal("not detected as a bundle")
	}
	got, err := Bundle(data, policy, Options{})
	if err != nil {
		t.Fatal(err)
	}
	if got.Reason != WrongStatementType {
		t.Fatalf("reason %q (%s), want %q", got.Reason, got.Detail, WrongStatementType)
	}
	if got.SignerIdentity == nil || got.SignerIdentity.Issuer != policy.Issuer {
		t.Fatalf("signer identity %+v", got.SignerIdentity)
	}
}

func TestKeylessWrongIdentity(t *testing.T) {
	data, policy := keylessFixture(t)
	policy.IdentityRegexp = "^https://github.com/someone-else/"
	got, err := Bundle(data, policy, Options{})
	if err != nil {
		t.Fatal(err)
	}
	if got.Reason != NoValidSignature {
		t.Fatalf("reason %q, want %q", got.Reason, NoValidSignature)
	}
}

func TestKeylessTamperedPayload(t *testing.T) {
	data, policy := keylessFixture(t)
	var doc map[string]any
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatal(err)
	}
	env := doc["dsseEnvelope"].(map[string]any)
	payload, _ := base64.StdEncoding.DecodeString(env["payload"].(string))
	env["payload"] = base64.StdEncoding.EncodeToString(bytes.Replace(payload, []byte("sigstore"), []byte("sigstorf"), 1))
	tampered, _ := json.Marshal(doc)
	got, err := Bundle(tampered, policy, Options{})
	if err != nil {
		t.Fatal(err)
	}
	if got.Reason != NoValidSignature {
		t.Fatalf("reason %q (%s), want %q", got.Reason, got.Detail, NoValidSignature)
	}
}

func TestKeylessNeedsIdentity(t *testing.T) {
	data, policy := keylessFixture(t)
	policy.Issuer = ""
	if _, err := Bundle(data, policy, Options{}); err != ErrNoIdentity {
		t.Fatalf("err %v, want ErrNoIdentity", err)
	}
}

func TestEnvelopeIsNotABundle(t *testing.T) {
	if IsBundle(read(t, "envelopes/patch-ecdsa.intoto.jsonl")) {
		t.Fatal("an envelope was detected as a bundle")
	}
}
