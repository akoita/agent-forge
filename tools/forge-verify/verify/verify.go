// Package verify checks a signed Agent Forge run report offline.
//
// The checks, their order and the reason codes are specified in
// docs/attestations/run-report-v1.md and shared with the Python verifier
// (agent_forge.evidence.verify) through tests/fixtures/evidence/vectors.json.
package verify

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"sort"

	"github.com/secure-systems-lab/go-securesystemslib/dsse"
)

// Constants of the format.
const (
	ResultSchema  = "agent-forge-evidence-verification-v1"
	PayloadType   = "application/vnd.in-toto+json"
	StatementType = "https://in-toto.io/Statement/v1"
	PredicateType = "https://github.com/akoita/agent-forge/blob/main/docs/attestations/run-report-v1.md"
	ReportSchema  = "agent-forge-run-result-v1"
	PatchSubject  = "change.patch"
	OutputPrefix  = "outputs/"
)

// Reason says why verification ended where it did.
type Reason string

// Reason codes, in the order the checks run.
const (
	Verified            Reason = "verified"
	MalformedEnvelope   Reason = "malformed_envelope"
	WrongPayloadType    Reason = "wrong_payload_type"
	NoValidSignature    Reason = "no_valid_signature"
	MalformedStatement  Reason = "malformed_statement"
	WrongStatementType  Reason = "wrong_statement_type"
	WrongPredicateType  Reason = "wrong_predicate_type"
	SubjectMismatch     Reason = "subject_mismatch"
	SubjectFileMismatch Reason = "subject_file_mismatch"
	CheckNotPassed      Reason = "check_not_passed"
)

// Identity is the signer of a keyless (Sigstore) bundle.
type Identity struct {
	Issuer  string `json:"issuer"`
	Subject string `json:"subject"`
}

// Result is the JSON result, shared with `agent-forge verify-evidence`.
type Result struct {
	SchemaVersion  string            `json:"schema_version"`
	Verified       bool              `json:"verified"`
	Reason         Reason            `json:"reason"`
	Detail         string            `json:"detail"`
	KeyIDs         []string          `json:"keyids"`
	Subjects       []json.RawMessage `json:"subjects"`
	RunID          any               `json:"run_id"`
	RunState       any               `json:"run_state"`
	CheckReason    any               `json:"check_reason"`
	SignerIdentity *Identity         `json:"signer_identity,omitempty"`
}

// Options are the caller's requirements beyond a valid signature.
type Options struct {
	// SubjectFiles maps a display name to file content; each must match a subject.
	SubjectFiles map[string][]byte
	// RequirePassed fails unless the run's check ended "verified".
	RequirePassed bool
}

type state struct {
	keyIDs   []string
	subjects []json.RawMessage
	report   map[string]any
	identity *Identity
}

func (s *state) result(reason Reason, format string, args ...any) Result {
	r := Result{
		SchemaVersion:  ResultSchema,
		Verified:       reason == Verified,
		Reason:         reason,
		Detail:         fmt.Sprintf(format, args...),
		KeyIDs:         append([]string{}, s.keyIDs...),
		Subjects:       append([]json.RawMessage{}, s.subjects...),
		SignerIdentity: s.identity,
	}
	if s.report != nil {
		r.RunID, r.RunState = s.report["run_id"], s.report["state"]
		if v, ok := s.report["verification"].(map[string]any); ok {
			r.CheckReason = v["reason"]
		}
	}
	return r
}

type rawEnvelope struct {
	Payload     *string         `json:"payload"`
	PayloadType *string         `json:"payloadType"`
	Signatures  *[]rawSignature `json:"signatures"`
}

type rawSignature struct {
	KeyID any     `json:"keyid"`
	Sig   *string `json:"sig"`
}

// firstLine returns the first non-empty line, for the .intoto.jsonl convention.
func firstLine(data []byte) []byte {
	trimmed := bytes.TrimSpace(data)
	if i := bytes.IndexByte(trimmed, '\n'); i >= 0 {
		return trimmed[:i]
	}
	return trimmed
}

// parseEnvelope reads a DSSE envelope strictly: standard base64 with padding.
func parseEnvelope(data []byte) (*dsse.Envelope, []byte, error) {
	var raw rawEnvelope
	if err := json.Unmarshal(firstLine(data), &raw); err != nil {
		return nil, nil, fmt.Errorf("the envelope is not a JSON object: %v", err)
	}
	if raw.Payload == nil || raw.PayloadType == nil {
		return nil, nil, fmt.Errorf("the envelope needs a string payload and payloadType")
	}
	if raw.Signatures == nil {
		return nil, nil, fmt.Errorf("the envelope needs a signatures list")
	}
	payload, err := base64.StdEncoding.Strict().DecodeString(*raw.Payload)
	if err != nil {
		return nil, nil, fmt.Errorf("the envelope holds a value that is not standard base64")
	}
	env := &dsse.Envelope{Payload: *raw.Payload, PayloadType: *raw.PayloadType}
	for _, s := range *raw.Signatures {
		if s.Sig == nil {
			return nil, nil, fmt.Errorf("each envelope signature needs a string sig")
		}
		if _, err := base64.StdEncoding.Strict().DecodeString(*s.Sig); err != nil {
			return nil, nil, fmt.Errorf("the envelope holds a value that is not standard base64")
		}
		keyID, _ := s.KeyID.(string)
		env.Signatures = append(env.Signatures, dsse.Signature{KeyID: keyID, Sig: *s.Sig})
	}
	return env, payload, nil
}

// Envelope verifies a DSSE envelope signed with one of the trusted keys.
func Envelope(data []byte, keys []*PublicKey, opts Options) Result {
	s := &state{}
	env, payload, err := parseEnvelope(data)
	if err != nil {
		return s.result(MalformedEnvelope, "%v", err)
	}
	if env.PayloadType != PayloadType {
		return s.result(WrongPayloadType, "payload type is %q", env.PayloadType)
	}
	verifiers := make([]dsse.Verifier, 0, len(keys))
	for _, k := range keys {
		verifiers = append(verifiers, k)
	}
	if len(verifiers) > 0 && len(env.Signatures) > 0 {
		ev, err := dsse.NewEnvelopeVerifier(verifiers...)
		if err == nil {
			accepted, _ := ev.Verify(context.Background(), env)
			for _, a := range accepted {
				s.keyIDs = append(s.keyIDs, a.KeyID)
			}
		}
	}
	if len(s.keyIDs) == 0 {
		return s.result(NoValidSignature, "no trusted key signed this envelope")
	}
	return checkPayload(s, payload, opts)
}

// checkPayload runs the statement, subject and option checks on a verified payload.
func checkPayload(s *state, payload []byte, opts Options) Result {
	var statement map[string]any
	if err := json.Unmarshal(payload, &statement); err != nil || statement == nil {
		return s.result(MalformedStatement, "the payload is not a JSON object")
	}
	if statement["_type"] != StatementType {
		return s.result(WrongStatementType, "statement type is %v", statement["_type"])
	}
	if statement["predicateType"] != PredicateType {
		return s.result(WrongPredicateType, "predicate type is %v", statement["predicateType"])
	}
	predicate, _ := statement["predicate"].(map[string]any)
	report, _ := predicate["run_report"].(map[string]any)
	signed, ok := subjectPairs(statement["subject"])
	if report == nil || !ok {
		return s.result(MalformedStatement, "the statement needs subjects and a run_report")
	}
	s.report = report
	var rawStatement struct {
		Subject []json.RawMessage `json:"subject"`
	}
	_ = json.Unmarshal(payload, &rawStatement)
	s.subjects = rawStatement.Subject
	expected, err := ExpectedSubjects(report)
	if err != nil {
		return s.result(SubjectMismatch, "%v", err)
	}
	if !sameSet(signed, expected) {
		return s.result(SubjectMismatch, "the subjects differ from the patch and outputs the report names")
	}
	digests := map[string]bool{}
	for pair := range signed {
		digests[pair.digest] = true
	}
	names := make([]string, 0, len(opts.SubjectFiles))
	for name := range opts.SubjectFiles {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		sum := sha256.Sum256(opts.SubjectFiles[name])
		if !digests[hex.EncodeToString(sum[:])] {
			return s.result(SubjectFileMismatch, "%s matches no signed subject", name)
		}
	}
	verification, _ := report["verification"].(map[string]any)
	if opts.RequirePassed && verification["reason"] != "verified" {
		return s.result(CheckNotPassed, "the run's check ended %v, not verified", verification["reason"])
	}
	return s.result(Verified, "signature, statement and subjects are valid")
}

type subject struct{ name, digest string }

func subjectPairs(value any) (map[subject]bool, bool) {
	list, ok := value.([]any)
	if !ok || len(list) == 0 {
		return nil, false
	}
	pairs := map[subject]bool{}
	for _, entry := range list {
		obj, ok := entry.(map[string]any)
		if !ok {
			return nil, false
		}
		name, okName := obj["name"].(string)
		digest, okDigest := obj["digest"].(map[string]any)
		if !okName || !okDigest {
			return nil, false
		}
		sha, ok := digest["sha256"].(string)
		if !ok {
			return nil, false
		}
		pairs[subject{name, sha}] = true
	}
	return pairs, true
}

func sameSet(a, b map[subject]bool) bool {
	if len(a) != len(b) {
		return false
	}
	for k := range a {
		if !b[k] {
			return false
		}
	}
	return true
}

// ExpectedSubjects derives the subjects a run report implies: the patch for a
// patch run, and each declared output.
func ExpectedSubjects(report map[string]any) (map[subject]bool, error) {
	if report["schema_version"] != ReportSchema {
		return nil, fmt.Errorf("expected a %s report, got %v", ReportSchema, report["schema_version"])
	}
	verification, ok := report["verification"].(map[string]any)
	if !ok {
		return nil, fmt.Errorf("only a verified run can be signed")
	}
	out := map[subject]bool{}
	kind, present := verification["kind"]
	if !present || kind == "patch" {
		patch, ok := verification["patch"].(string)
		if !ok {
			return nil, fmt.Errorf("the report's verification has no patch to attest")
		}
		sum := sha256.Sum256([]byte(patch))
		digest := hex.EncodeToString(sum[:])
		if recorded, ok := verification["patch_sha256"]; ok && recorded != nil && recorded != digest {
			return nil, fmt.Errorf("the report's patch_sha256 does not match its patch")
		}
		out[subject{PatchSubject, digest}] = true
	}
	if outputs, ok := verification["artifacts"].(map[string]any); ok {
		for path, entry := range outputs {
			obj, _ := entry.(map[string]any)
			sha, ok := obj["sha256"].(string)
			if !ok {
				return nil, fmt.Errorf("the report's output %q has no SHA-256", path)
			}
			out[subject{OutputPrefix + path, sha}] = true
		}
	}
	if len(out) == 0 {
		return nil, fmt.Errorf("the report names nothing to attest: no patch and no outputs")
	}
	return out, nil
}
