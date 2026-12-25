package verify

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/secure-systems-lab/go-securesystemslib/dsse"
)

// Constants of the chain format, specified in docs/attestations/change-chain-v1.md
// and docs/attestations/approval-v1.md.
const (
	ChainResultSchema     = "agent-forge-chain-verification-v1"
	ChainPredicateType    = "https://github.com/akoita/agent-forge/blob/main/docs/attestations/change-chain-v1.md"
	ApprovalPredicateType = "https://github.com/akoita/agent-forge/blob/main/docs/attestations/approval-v1.md"
	ChainFile             = "chain.intoto.jsonl"
	chainLink             = "chain"
)

// Chain reason codes. Each failure also names the link that failed.
const (
	ChainInvalid    Reason = "chain_invalid"
	LinkMissing     Reason = "link_missing"
	LinkChanged     Reason = "link_changed"
	LinkInvalid     Reason = "link_invalid"
	LinkMismatch    Reason = "link_mismatch"
	ApprovalMissing Reason = "approval_missing"
)

// frozenSections are the spec sections an approval covers, in digest order.
var frozenSections = []string{"Goal", "Non-goals", "Acceptance checks", "Check files"}

// CheckedLink is a link that held.
type CheckedLink struct {
	Name   string `json:"name"`
	Kind   any    `json:"kind"`
	Detail string `json:"detail"`
}

// ChainResult is the JSON result of verifying a chain, shared with
// `agent-forge evidence verify-chain`.
type ChainResult struct {
	SchemaVersion string            `json:"schema_version"`
	Verified      bool              `json:"verified"`
	Reason        Reason            `json:"reason"`
	Link          string            `json:"link"`
	Detail        string            `json:"detail"`
	KeyIDs        []string          `json:"keyids"`
	Subjects      []json.RawMessage `json:"subjects"`
	Links         []CheckedLink     `json:"links"`
}

// ChainOptions are the caller's requirements for a chain.
type ChainOptions struct {
	// ApproverKeys are the approvers the caller trusts.
	ApproverKeys []*PublicKey
	// RequireApproval fails unless a trusted approver approved the change.
	RequireApproval bool
}

type chainState struct {
	keys      []*PublicKey
	opts      ChainOptions
	files     map[string][]byte
	keyIDs    []string
	rawSubs   []json.RawMessage
	subjects  map[subject]bool
	done      []CheckedLink
	runReport map[string]any
	runSHA    string
	approved  int
}

func (c *chainState) end(reason Reason, link, format string, args ...any) ChainResult {
	return ChainResult{
		SchemaVersion: ChainResultSchema,
		Verified:      reason == Verified,
		Reason:        reason,
		Link:          link,
		Detail:        fmt.Sprintf(format, args...),
		KeyIDs:        append([]string{}, c.keyIDs...),
		Subjects:      append([]json.RawMessage{}, c.rawSubs...),
		Links:         append([]CheckedLink{}, c.done...),
	}
}

func sha256Hex(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// acceptedKeyIDs returns the ids of the trusted keys that signed env.
func acceptedKeyIDs(env *dsse.Envelope, keys []*PublicKey) []string {
	if len(keys) == 0 || len(env.Signatures) == 0 {
		return nil
	}
	verifiers := make([]dsse.Verifier, 0, len(keys))
	for _, k := range keys {
		verifiers = append(verifiers, k)
	}
	ev, err := dsse.NewEnvelopeVerifier(verifiers...)
	if err != nil {
		return nil
	}
	accepted, _ := ev.Verify(context.Background(), env)
	ids := make([]string, 0, len(accepted))
	for _, a := range accepted {
		ids = append(ids, a.KeyID)
	}
	return ids
}

// statementOf parses a DSSE envelope and returns it with its in-toto statement.
func statementOf(data []byte) (*dsse.Envelope, []byte, map[string]any, error) {
	env, payload, err := parseEnvelope(data)
	if err != nil {
		return nil, nil, nil, err
	}
	var statement map[string]any
	if err := json.Unmarshal(payload, &statement); err != nil || statement == nil {
		return nil, nil, nil, errors.New("the payload is not a JSON object")
	}
	if statement["_type"] != StatementType {
		return nil, nil, nil, errors.New("the payload is not an in-toto v1 statement")
	}
	return env, payload, statement, nil
}

// loosePairs reads subjects without refusing malformed entries.
func loosePairs(value any) map[subject]bool {
	pairs := map[subject]bool{}
	list, _ := value.([]any)
	for _, entry := range list {
		obj, _ := entry.(map[string]any)
		digest, ok := obj["digest"].(map[string]any)
		if !ok {
			continue
		}
		pairs[subject{fmt.Sprint(obj["name"]), fmt.Sprint(digest["sha256"])}] = true
	}
	return pairs
}

func text(value any) string {
	s, _ := value.(string)
	return s
}

func runSpecDigest(report map[string]any) string {
	verification, _ := report["verification"].(map[string]any)
	spec, _ := verification["spec"].(map[string]any)
	return text(spec["digest"])
}

// splitSpec returns a spec's header fields and its "## " sections, as
// agent_forge.agent.frozen_spec reads them.
func splitSpec(content string) (map[string]string, map[string]string) {
	header := map[string]string{}
	lines := strings.Split(content, "\n")
	body := lines
	end := -1
	if strings.TrimSpace(lines[0]) == "---" {
		for i := 1; i < len(lines); i++ {
			if lines[i] == "---" {
				end = i
				break
			}
		}
	}
	if end > 0 {
		for _, line := range lines[1:end] {
			key, value, found := strings.Cut(line, ":")
			if !found || !isHeaderKey(key) {
				continue
			}
			header[key] = strings.Trim(strings.TrimSpace(value), "'\"")
		}
		body = lines[end+1:]
	}
	sections := map[string]string{}
	current, has, inFence := "", false, false
	for _, line := range body {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(trimmed, "```") || strings.HasPrefix(trimmed, "~~~") {
			inFence = !inFence
		}
		if name, ok := heading(line); ok && !inFence {
			current, has = name, true
			sections[current] = ""
		} else if has {
			sections[current] += line + "\n"
		}
	}
	return header, sections
}

// isHeaderKey says whether key is a header field name: ASCII letters, digits, "_" and "-".
func isHeaderKey(key string) bool {
	for _, r := range key {
		letter := (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z')
		if !letter && (r < '0' || r > '9') && r != '_' && r != '-' {
			return false
		}
	}
	return key != ""
}

// heading returns the name of a "## Name" line.
func heading(line string) (string, bool) {
	rest, ok := strings.CutPrefix(line, "##")
	if !ok || rest == "" {
		return "", false
	}
	first, _ := utf8.DecodeRuneInString(rest)
	name := strings.TrimSpace(rest)
	if !unicode.IsSpace(first) || name == "" {
		return "", false
	}
	return name, true
}

// SpecFrozenDigest returns the frozen_sha256 a spec records and the digest of
// its frozen sections.
func SpecFrozenDigest(content []byte) (recorded, found string, err error) {
	if !utf8.Valid(content) {
		return "", "", errors.New("the spec is not UTF-8 text")
	}
	header, sections := splitSpec(string(content))
	var b strings.Builder
	for _, name := range frozenSections {
		b.WriteString("## " + name + "\n" + strings.TrimSpace(sections[name]) + "\n")
	}
	return header["frozen_sha256"], sha256Hex([]byte(b.String())), nil
}

func (c *chainState) checkRun(link map[string]any, content []byte) (Reason, string) {
	result := Envelope(content, c.keys, Options{})
	if !result.Verified {
		return LinkInvalid, fmt.Sprintf("%s: %s", result.Reason, result.Detail)
	}
	_, _, statement, err := statementOf(content)
	if err != nil {
		return LinkInvalid, err.Error()
	}
	if !sameSet(loosePairs(statement["subject"]), c.subjects) {
		return LinkMismatch, "the run's subjects are not the chain's subjects"
	}
	predicate, _ := statement["predicate"].(map[string]any)
	c.runReport, _ = predicate["run_report"].(map[string]any)
	c.runSHA = sha256Hex(content)
	if runSpecDigest(c.runReport) != text(link["spec_digest"]) {
		return LinkMismatch, "the chain records another spec digest for this run"
	}
	return Verified, fmt.Sprintf("run %v, check %v", result.RunID, result.CheckReason)
}

func (c *chainState) checkSpec(link map[string]any, content []byte) (Reason, string) {
	recorded, found, err := SpecFrozenDigest(content)
	if err != nil {
		return LinkInvalid, err.Error()
	}
	if found != runSpecDigest(c.runReport) {
		return LinkMismatch, "the run was not checked against this spec"
	}
	if found != recorded || found != text(link["frozen_sha256"]) {
		return LinkMismatch, fmt.Sprintf("the spec's frozen sections give %s, not the approved digest", found)
	}
	return Verified, "frozen " + found[:12]
}

func (c *chainState) checkApproval(content []byte) (Reason, string) {
	env, _, statement, err := statementOf(content)
	if env == nil {
		return LinkInvalid, err.Error()
	}
	signers := acceptedKeyIDs(env, c.opts.ApproverKeys)
	if len(signers) == 0 {
		return LinkInvalid, "no trusted approver key signed this approval"
	}
	predicate, ok := statement["predicate"].(map[string]any)
	if statement["predicateType"] != ApprovalPredicateType || !ok {
		return LinkInvalid, "the file is not an approval statement"
	}
	run, _ := predicate["run"].(map[string]any)
	if text(run["envelope_sha256"]) != c.runSHA || !sameSet(loosePairs(statement["subject"]), c.subjects) {
		return LinkMismatch, "the approval is for another run or another change"
	}
	decision := text(predicate["decision"])
	if decision == "approved" {
		c.approved++
	}
	return Verified, fmt.Sprintf("%v %s (key %s)", predicate["approver"], decision, signers[0][:12])
}

func (c *chainState) checkLink(link map[string]any) (Reason, string) {
	file, isString := link["file"].(string)
	content, present := c.files[file]
	if !isString || !present {
		return LinkMissing, fmt.Sprintf("the file %v is not in the chain folder", link["file"])
	}
	if sha256Hex(content) != text(link["sha256"]) {
		return LinkChanged, fmt.Sprintf("%s differs from the signed digest", file)
	}
	switch link["kind"] {
	case "run":
		return c.checkRun(link, content)
	case "spec":
		return c.checkSpec(link, content)
	case "approval":
		return c.checkApproval(content)
	}
	if title := text(link["title"]); title != "" {
		return Verified, title
	}
	return Verified, file
}

func kindOrder(link map[string]any) int {
	switch link["kind"] {
	case "run":
		return 0
	case "spec":
		return 1
	case "approval":
		return 2
	}
	return 3
}

// Chain verifies a chain folder given as file name to content. keys are
// trusted for the chain and for the run evidence.
func Chain(files map[string][]byte, keys []*PublicKey, opts ChainOptions) ChainResult {
	c := &chainState{keys: keys, opts: opts, files: files}
	data, ok := files[ChainFile]
	if !ok {
		return c.end(LinkMissing, chainLink, "there is no %s", ChainFile)
	}
	env, payload, statement, err := statementOf(data)
	if env != nil {
		c.keyIDs = acceptedKeyIDs(env, keys)
	}
	if err != nil {
		return c.end(ChainInvalid, chainLink, "%v", err)
	}
	if env.PayloadType != PayloadType || len(c.keyIDs) == 0 {
		return c.end(ChainInvalid, chainLink, "%s: no trusted key signed the chain", NoValidSignature)
	}
	predicate, _ := statement["predicate"].(map[string]any)
	links, isList := predicate["links"].([]any)
	if statement["predicateType"] != ChainPredicateType || !isList {
		return c.end(ChainInvalid, chainLink, "the file is not a change chain")
	}
	var raw struct {
		Subject []json.RawMessage `json:"subject"`
	}
	_ = json.Unmarshal(payload, &raw)
	c.rawSubs = raw.Subject
	c.subjects = loosePairs(statement["subject"])
	typed := make([]map[string]any, 0, len(links))
	runs, hasSpec := 0, false
	for _, entry := range links {
		link, ok := entry.(map[string]any)
		if !ok {
			return c.end(ChainInvalid, chainLink, "a chain has exactly one run")
		}
		if link["kind"] == "run" {
			runs++
		}
		hasSpec = hasSpec || link["kind"] == "spec"
		typed = append(typed, link)
	}
	if runs != 1 {
		return c.end(ChainInvalid, chainLink, "a chain has exactly one run")
	}
	sort.SliceStable(typed, func(i, j int) bool { return kindOrder(typed[i]) < kindOrder(typed[j]) })
	for _, link := range typed {
		name, isString := link["name"].(string)
		if !isString {
			name = "None"
		}
		reason, detail := c.checkLink(link)
		if reason != Verified {
			return c.end(reason, name, "%s", detail)
		}
		c.done = append(c.done, CheckedLink{Name: name, Kind: link["kind"], Detail: detail})
	}
	if runSpec := runSpecDigest(c.runReport); runSpec != "" && !hasSpec {
		return c.end(LinkMissing, "spec", "the run used the spec %s; it is not here", runSpec)
	}
	if opts.RequireApproval && c.approved == 0 {
		return c.end(ApprovalMissing, "approval", "no trusted approver approved this change")
	}
	return c.end(Verified, "", "%d links hold", len(typed))
}
