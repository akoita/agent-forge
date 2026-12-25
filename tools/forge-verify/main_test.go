package main

import (
	"bytes"
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"
)

var fixtures = filepath.Join("..", "..", "tests", "fixtures", "evidence")

func fx(rel string) string { return filepath.Join(fixtures, rel) }

func TestExitCodesAndJSON(t *testing.T) {
	cases := []struct {
		name string
		args []string
		code int
		want string
	}{
		{"verified", []string{"--key", fx("keys/ecdsa.pub"), fx("envelopes/patch-ecdsa.intoto.jsonl")}, 0, `"reason": "verified"`},
		{"subject file", []string{"--key", fx("keys/ecdsa.pub"), "--subject-file", fx("files/change.patch"), fx("envelopes/patch-ecdsa.intoto.jsonl")}, 0, `"verified": true`},
		{"require passed", []string{"--key", fx("keys/ecdsa.pub"), "--require-passed", fx("envelopes/failed-run.intoto.jsonl")}, 1, `"reason": "check_not_passed"`},
		{"untrusted", []string{"--key", fx("keys/other.pub"), fx("envelopes/patch-ecdsa.intoto.jsonl")}, 1, `"reason": "no_valid_signature"`},
		{"text", []string{"--format", "text", "--key", fx("keys/ed25519.pub"), fx("envelopes/patch-ed25519.intoto.jsonl")}, 0, "VERIFIED (verified)"},
		{"no key", []string{fx("envelopes/patch-ecdsa.intoto.jsonl")}, 2, ""},
		{"no file", []string{"--key", fx("keys/ecdsa.pub"), fx("missing.jsonl")}, 2, ""},
		{"bad key", []string{"--key", fx("files/change.patch"), fx("envelopes/patch-ecdsa.intoto.jsonl")}, 2, ""},
		{"no args", nil, 2, ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			var out, errOut bytes.Buffer
			code := run(c.args, &out, &errOut)
			if code != c.code {
				t.Fatalf("exit %d, want %d; stderr %s", code, c.code, errOut.String())
			}
			if c.want != "" && !strings.Contains(out.String(), c.want) {
				t.Fatalf("output %s does not contain %s", out.String(), c.want)
			}
			if c.code != 2 && strings.HasPrefix(c.want, `"`) {
				var parsed map[string]any
				if err := json.Unmarshal(out.Bytes(), &parsed); err != nil {
					t.Fatal(err)
				}
				if parsed["schema_version"] != "agent-forge-evidence-verification-v1" {
					t.Fatalf("schema_version %v", parsed["schema_version"])
				}
			}
		})
	}
}

func TestKeylessNeedsAnIdentity(t *testing.T) {
	var out, errOut bytes.Buffer
	bundle := filepath.Join(t.TempDir(), "b.sigstore.json")
	writeFile(t, bundle, `{"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json"}`)
	if code := run([]string{bundle}, &out, &errOut); code != 2 {
		t.Fatalf("exit %d, want 2", code)
	}
	if !strings.Contains(errOut.String(), "certificate-oidc-issuer") {
		t.Fatalf("stderr %s", errOut.String())
	}
}

func TestChainFolder(t *testing.T) {
	keys := []string{"--key", fx("keys/ed25519.pub"), "--approver-key", fx("keys/approver.pub")}
	cases := []struct {
		name string
		args []string
		code int
		want string
	}{
		{"verified", append(keys[:len(keys):len(keys)], "--require-approval", fx("chains/complete")), 0, `"reason": "verified"`},
		{"text", append(keys[:len(keys):len(keys)], "--format", "text", fx("chains/complete")), 0, "ok   approval:1: Dana approved"},
		{"changed spec", append(keys[:len(keys):len(keys)], fx("chains/spec-changed")), 1, `"link": "spec"`},
		{"changed spec, text", append(keys[:len(keys):len(keys)], "--format", "text", fx("chains/spec-changed")), 1, "NOT VERIFIED (link_changed): link spec"},
		{"no approver", []string{"--key", fx("keys/ed25519.pub"), fx("chains/complete")}, 1, `"reason": "link_invalid"`},
		{"no key", []string{fx("chains/complete")}, 2, ""},
		{"bad approver key", []string{"--key", fx("keys/ed25519.pub"), "--approver-key", fx("files/change.patch"), fx("chains/complete")}, 2, ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			var out, errOut bytes.Buffer
			code := run(c.args, &out, &errOut)
			if code != c.code {
				t.Fatalf("exit %d, want %d; stderr %s", code, c.code, errOut.String())
			}
			if !strings.Contains(out.String(), c.want) {
				t.Fatalf("output %s does not contain %s", out.String(), c.want)
			}
		})
	}
}
