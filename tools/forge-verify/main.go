// Command forge-verify checks a signed Agent Forge run report offline.
//
//	forge-verify --key evidence.pub [--require-passed] [--subject-file change.patch] run.json.intoto.jsonl
//	forge-verify --certificate-oidc-issuer https://token.actions.githubusercontent.com \
//	  --certificate-identity-regexp '^https://github.com/acme/app/' run.json.sigstore.json
//
// Exit codes: 0 verified, 1 not verified, 2 usage or input error.
// The JSON result is documented in docs/features/signed-evidence.md.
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
	var keys, subjectFiles multiFlag
	fs.Var(&keys, "key", "trusted public key PEM (repeatable)")
	fs.Var(&subjectFiles, "subject-file", "file that must match a signed subject, such as change.patch (repeatable)")
	requirePassed := fs.Bool("require-passed", false, "fail unless the run's check ended verified")
	format := fs.String("format", "json", "output: json or text")
	issuer := fs.String("certificate-oidc-issuer", "", "keyless: required OIDC issuer")
	issuerRe := fs.String("certificate-oidc-issuer-regexp", "", "keyless: OIDC issuer pattern")
	identity := fs.String("certificate-identity", "", "keyless: required certificate identity")
	identityRe := fs.String("certificate-identity-regexp", "", "keyless: certificate identity pattern")
	trustedRoot := fs.String("trusted-root", "", "keyless: Sigstore trusted_root.json, for offline use")
	showVersion := fs.Bool("version", false, "print the version and exit")
	fs.Usage = func() {
		fmt.Fprintln(stderr, "usage: forge-verify [flags] <run.json.intoto.jsonl | run.json.sigstore.json>")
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
		var trusted []*verify.PublicKey
		for _, path := range keys {
			pemData, err := os.ReadFile(path)
			if err == nil {
				var key *verify.PublicKey
				key, err = verify.ParsePublicKey(pemData)
				trusted = append(trusted, key)
			}
			if err != nil {
				fmt.Fprintf(stderr, "forge-verify: %s: %v\n", path, err)
				return exitUsage
			}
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
