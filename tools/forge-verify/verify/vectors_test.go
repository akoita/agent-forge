package verify

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// vectorsDir holds the test vectors shared with the Python signer (#850).
var vectorsDir = filepath.Join("..", "..", "..", "tests", "fixtures", "evidence")

type vectorCase struct {
	Name           string   `json:"name"`
	Envelope       string   `json:"envelope"`
	Keys           []string `json:"keys"`
	SubjectFiles   []string `json:"subject_files"`
	RequirePassed  bool     `json:"require_passed"`
	ExpectedReason Reason   `json:"expected_reason"`
}

func loadCases(t *testing.T) []vectorCase {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(vectorsDir, "vectors.json"))
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Cases []vectorCase `json:"cases"`
	}
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatal(err)
	}
	if len(doc.Cases) == 0 {
		t.Fatal("no vector cases")
	}
	return doc.Cases
}

func read(t *testing.T, rel string) []byte {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(vectorsDir, rel))
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestSharedVectors(t *testing.T) {
	for _, c := range loadCases(t) {
		t.Run(c.Name, func(t *testing.T) {
			var keys []*PublicKey
			for _, k := range c.Keys {
				key, err := ParsePublicKey(read(t, k))
				if err != nil {
					t.Fatal(err)
				}
				keys = append(keys, key)
			}
			files := map[string][]byte{}
			for _, f := range c.SubjectFiles {
				files[filepath.Base(f)] = read(t, f)
			}
			got := Envelope(read(t, c.Envelope), keys, Options{SubjectFiles: files, RequirePassed: c.RequirePassed})
			if got.Reason != c.ExpectedReason {
				t.Fatalf("reason %q (%s), want %q", got.Reason, got.Detail, c.ExpectedReason)
			}
			if got.Verified != (c.ExpectedReason == Verified) {
				t.Fatalf("verified = %v for reason %q", got.Verified, got.Reason)
			}
		})
	}
}

func TestResultCarriesRunFacts(t *testing.T) {
	key, err := ParsePublicKey(read(t, "keys/ecdsa.pub"))
	if err != nil {
		t.Fatal(err)
	}
	got := Envelope(read(t, "envelopes/failed-run.intoto.jsonl"), []*PublicKey{key}, Options{})
	if !got.Verified || got.RunID != "run-0001" || got.RunState != "failed" || got.CheckReason != "verification_failed" {
		t.Fatalf("unexpected result: %+v", got)
	}
	if len(got.KeyIDs) != 1 || got.KeyIDs[0] != key.keyID {
		t.Fatalf("keyids %v, want [%s]", got.KeyIDs, key.keyID)
	}
	if got.SchemaVersion != ResultSchema || len(got.Subjects) != 1 {
		t.Fatalf("unexpected result: %+v", got)
	}
}

func TestRejectsOtherCurves(t *testing.T) {
	// A P-384 public key.
	pem := []byte(`-----BEGIN PUBLIC KEY-----
MHYwEAYHKoZIzj0CAQYFK4EEACIDYgAEZsCxcg3d7t+z/G4BIQ4tnmPkKp3yZW4n
lSHAeqTQwpnl6l4eXMunLGZRWTWH/BLH5g4h25T4bdtYiWJ3fA/MvwGsiNaQTKFs
A7xBo+6Xkfvd0zPhR3J1m6BzgjWHFMoH
-----END PUBLIC KEY-----
`)
	if _, err := ParsePublicKey(pem); err == nil {
		t.Fatal("a P-384 key was accepted")
	}
}
