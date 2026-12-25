// Command forge-verify checks a signed Agent Forge run report offline.
//
//	forge-verify --key evidence.pub [--require-passed] [--subject-file change.patch] run.json.intoto.jsonl
//	forge-verify --certificate-oidc-issuer https://token.actions.githubusercontent.com \
//	  --certificate-identity-regexp '^https://github.com/acme/app/' run.json.sigstore.json
//
//	forge-verify --key evidence.pub --approver-key dana.pub --require-approval run.json.chain/
//
// A folder is checked as an evidence chain (docs/attestations/change-chain-v1.md).
//
// Exit codes: 0 verified, 1 not verified, 2 usage or input error.
// The JSON results are documented in docs/features/signed-evidence.md and
// docs/attestations/change-chain-v1.md.
package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"

	"github.com/akoita/agent-forge/tools/forge-verify/verify"
	"github.com/sigstore/sigstore-go/pkg/root"
)

// version is set at build time with -ldflags "-X main.version=...".
var version = "dev"

const (
	exitVerified    = 0
	exitNotVerified = 1
	exitUsage       = 2
)

type multiFlag []string

func (m *multiFlag) String() string     { return fmt.Sprint(*m) }
func (m *multiFlag) Set(v string) error { *m = append(*m, v); return nil }

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	fs := flag.NewFlagSet("forge-verify", flag.ContinueOnError)
	fs.SetOutput(stderr)
	var keys, subjectFiles, approverKeys multiFlag
	fs.Var(&keys, "key", "trusted public key PEM (repeatable)")
	fs.Var(&subjectFiles, "subject-file", "file that must match a signed subject, such as change.patch (repeatable)")
	fs.Var(&approverKeys, "approver-key", "chain: a trusted approver's public key PEM (repeatable)")
	requireApproval := fs.Bool("require-approval", false, "chain: fail unless a trusted approver approved")
	requirePassed := fs.Bool("require-passed", false, "fail unless the run's check ended verified")
	format := fs.String("format", "json", "output: json or text")
	issuer := fs.String("certificate-oidc-issuer", "", "keyless: required OIDC issuer")
	issuerRe := fs.String("certificate-oidc-issuer-regexp", "", "keyless: OIDC issuer pattern")
	identity := fs.String("certificate-identity", "", "keyless: required certificate identity")
	identityRe := fs.String("certificate-identity-regexp", "", "keyless: certificate identity pattern")
	trustedRoot := fs.String("trusted-root", "", "keyless: Sigstore trusted_root.json, for offline use")
	showVersion := fs.Bool("version", false, "print the version and exit")
	fs.Usage = func() {
		fmt.Fprintln(stderr, "usage: forge-verify [flags] <run.json.intoto.jsonl | run.json.sigstore.json | chain folder>")
		fs.PrintDefaults()
	}
	if err := fs.Parse(args); err != nil {
		return exitUsage
	}
	if *showVersion {
		fmt.Fprintln(stdout, "forge-verify", version)
		return exitVerified
	}
	if fs.NArg() != 1 || (*format != "json" && *format != "text") {
		fs.Usage()
		return exitUsage
	}
	if info, err := os.Stat(fs.Arg(0)); err == nil && info.IsDir() {
		return runChain(fs.Arg(0), keys, approverKeys, *requireApproval, *format, stdout, stderr)
	}
	data, err := os.ReadFile(fs.Arg(0))
	if err != nil {
		fmt.Fprintln(stderr, "forge-verify:", err)
		return exitUsage
	}
	opts := verify.Options{SubjectFiles: map[string][]byte{}, RequirePassed: *requirePassed}
	for _, path := range subjectFiles {
		content, err := os.ReadFile(path)
		if err != nil {
			fmt.Fprintln(stderr, "forge-verify:", err)
			return exitUsage
		}
		opts.SubjectFiles[filepath.Base(path)] = content
	}

	var result verify.Result
	if verify.IsBundle(data) {
		policy := verify.KeylessPolicy{Issuer: *issuer, IssuerRegexp: *issuerRe, Identity: *identity, IdentityRegexp: *identityRe}
		if *trustedRoot != "" {
			tr, err := root.NewTrustedRootFromPath(*trustedRoot)
			if err != nil {
				fmt.Fprintln(stderr, "forge-verify: cannot read the trusted root:", err)
				return exitUsage
			}
			policy.TrustedRoot = tr
		}
		result, err = verify.Bundle(data, policy, opts)
		if err != nil {
			fmt.Fprintln(stderr, "forge-verify:", err)
			return exitUsage
		}
	} else {
		if len(keys) == 0 {
			fmt.Fprintln(stderr, "forge-verify: a key-signed envelope needs at least one --key")
			return exitUsage
		}
		trusted, err := readKeys(keys)
		if err != nil {
			fmt.Fprintln(stderr, "forge-verify:", err)
			return exitUsage
		}
		result = verify.Envelope(data, trusted, opts)
	}

	if err := write(stdout, *format, result); err != nil {
		fmt.Fprintln(stderr, "forge-verify:", err)
		return exitUsage
	}
	if result.Verified {
		return exitVerified
	}
	return exitNotVerified
}

func readKeys(paths []string) ([]*verify.PublicKey, error) {
	var keys []*verify.PublicKey
	for _, path := range paths {
		pemData, err := os.ReadFile(path)
		if err != nil {
			return nil, err
		}
		key, err := verify.ParsePublicKey(pemData)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", path, err)
		}
		keys = append(keys, key)
	}
	return keys, nil
}

// runChain checks the evidence chain in folder.
func runChain(folder string, keys, approverKeys []string, requireApproval bool, format string, stdout, stderr io.Writer) int {
	fail := func(err error) int {
		fmt.Fprintln(stderr, "forge-verify:", err)
		return exitUsage
	}
	if len(keys) == 0 {
		return fail(errors.New("a chain needs at least one --key"))
	}
	trusted, err := readKeys(keys)
	if err != nil {
		return fail(err)
	}
	approvers, err := readKeys(approverKeys)
	if err != nil {
		return fail(err)
	}
	entries, err := os.ReadDir(folder)
	if err != nil {
		return fail(err)
	}
	files := map[string][]byte{}
	for _, entry := range entries {
		if !entry.Type().IsRegular() {
			continue
		}
		content, err := os.ReadFile(filepath.Join(folder, entry.Name()))
		if err != nil {
			return fail(err)
		}
		files[entry.Name()] = content
	}
	result := verify.Chain(files, trusted, verify.ChainOptions{ApproverKeys: approvers, RequireApproval: requireApproval})
	if format == "text" {
		for _, link := range result.Links {
			fmt.Fprintf(stdout, "ok   %s: %s\n", link.Name, link.Detail)
		}
		if result.Verified {
			fmt.Fprintf(stdout, "VERIFIED: %s\n", result.Detail)
		} else {
			fmt.Fprintf(stdout, "FAIL %s: %s\nNOT VERIFIED (%s): link %s\n", result.Link, result.Detail, result.Reason, result.Link)
		}
	} else {
		enc := json.NewEncoder(stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(result); err != nil {
			return fail(err)
		}
	}
	if result.Verified {
		return exitVerified
	}
	return exitNotVerified
}

func write(w io.Writer, format string, r verify.Result) error {
	if format == "text" {
		status := "NOT VERIFIED"
		if r.Verified {
			status = "VERIFIED"
		}
		_, err := fmt.Fprintf(w, "%s (%s): %s\n", status, r.Reason, r.Detail)
		return err
	}
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	if err := enc.Encode(r); err != nil {
		return errors.Join(errors.New("cannot write the result"), err)
	}
	return nil
}
