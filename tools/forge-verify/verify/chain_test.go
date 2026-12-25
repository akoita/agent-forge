package verify

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

type chainCase struct {
	Name            string   `json:"name"`
	Folder          string   `json:"folder"`
	Keys            []string `json:"keys"`
	ApproverKeys    []string `json:"approver_keys"`
	RequireApproval bool     `json:"require_approval"`
	ExpectedReason  Reason   `json:"expected_reason"`
	ExpectedLink    string   `json:"expected_link"`
}

func loadChainCases(t *testing.T) []chainCase {
	t.Helper()
	var doc struct {
		Cases []chainCase `json:"cases"`
	}
	if err := json.Unmarshal(read(t, "chain_vectors.json"), &doc); err != nil {
		t.Fatal(err)
	}
	if len(doc.Cases) == 0 {
		t.Fatal("no chain vector cases")
	}
	return doc.Cases
}

func readKeys(t *testing.T, paths []string) []*PublicKey {
	t.Helper()
	var keys []*PublicKey
	for _, p := range paths {
		key, err := ParsePublicKey(read(t, p))
		if err != nil {
			t.Fatal(err)
		}
		keys = append(keys, key)
	}
	return keys
}

func readFolder(t *testing.T, rel string) map[string][]byte {
	t.Helper()
	dir := filepath.Join(vectorsDir, rel)
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	files := map[string][]byte{}
	for _, e := range entries {
		data, err := os.ReadFile(filepath.Join(dir, e.Name()))
		if err != nil {
			t.Fatal(err)
		}
		files[e.Name()] = data
	}
	return files
}

func TestSharedChainVectors(t *testing.T) {
	for _, c := range loadChainCases(t) {
		t.Run(c.Name, func(t *testing.T) {
			opts := ChainOptions{ApproverKeys: readKeys(t, c.ApproverKeys), RequireApproval: c.RequireApproval}
			got := Chain(readFolder(t, c.Folder), readKeys(t, c.Keys), opts)
			if got.Reason != c.ExpectedReason || got.Link != c.ExpectedLink {
				t.Fatalf("got %q at %q (%s), want %q at %q", got.Reason, got.Link, got.Detail, c.ExpectedReason, c.ExpectedLink)
			}
			if got.Verified != (c.ExpectedReason == Verified) {
				t.Fatalf("verified = %v for reason %q", got.Verified, got.Reason)
			}
		})
	}
}

func TestChainResultListsLinks(t *testing.T) {
	keys := readKeys(t, []string{"keys/ed25519.pub"})
	opts := ChainOptions{ApproverKeys: readKeys(t, []string{"keys/approver.pub"})}
	got := Chain(readFolder(t, "chains/complete"), keys, opts)
	if !got.Verified || got.SchemaVersion != ChainResultSchema || len(got.Subjects) != 1 {
		t.Fatalf("unexpected result: %+v", got)
	}
	want := []string{"run", "spec", "approval:1", "record:1"}
	if len(got.Links) != len(want) {
		t.Fatalf("links %+v", got.Links)
	}
	for i, name := range want {
		if got.Links[i].Name != name {
			t.Fatalf("link %d is %q, want %q", i, got.Links[i].Name, name)
		}
	}
	got = Chain(readFolder(t, "chains/spec-changed"), keys, opts)
	if len(got.Links) != 1 || got.Links[0].Name != "run" {
		t.Fatalf("links before the failure: %+v", got.Links)
	}
}

func TestSpecFrozenDigestIgnoresHeadingsInFences(t *testing.T) {
	spec := []byte("---\nfrozen_sha256: 'abc'\n---\n## Goal\nx\n```\n## Non-goals\n```\n## Notes\nfree\n")
	recorded, found, err := SpecFrozenDigest(spec)
	if err != nil || recorded != "abc" {
		t.Fatalf("recorded %q, err %v", recorded, err)
	}
	want := sha256Hex([]byte("## Goal\nx\n```\n## Non-goals\n```\n## Non-goals\n\n## Acceptance checks\n\n## Check files\n\n"))
	if found != want {
		t.Fatalf("digest %s, want %s", found, want)
	}
	if _, _, err := SpecFrozenDigest([]byte{0xff, 0xfe}); err == nil {
		t.Fatal("bytes that are not UTF-8 were accepted")
	}
}
