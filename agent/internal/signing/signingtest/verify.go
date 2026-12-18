// Package signingtest is the verifier half of the protocol (section 4.4). It exists to test the
// signer and the client and is imported only by tests; the agent binary does not link it.
package signingtest

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"regexp"
	"strconv"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/signing"
)

// State is what the verifier knows: the clock, keys, nonces seen, revoked agents, the range.
type State struct {
	Now          int64             // server Unix seconds
	Keys         map[string]string // keyid -> Base64 public key
	SeenNonces   map[string]bool   // "<keyid>:<nonce>"; for enrol "enroll:<public_key>:<nonce>"
	Revoked      map[string]bool
	Min, Max     int
	KeyFromBody  bool // POST /enroll: keyid "enroll", key read from the body's public_key
	RecordNonces bool // record the nonce (step 9) when everything else passed
}

// Request is the part of an HTTP request the verifier looks at.
type Request struct {
	Method string
	Target string
	Header http.Header
	Body   []byte
}

var (
	protoRe   = regexp.MustCompile(`^[1-9][0-9]{0,4}$`)
	inputRe   = regexp.MustCompile(`^sig1=\("@method" "@request-target" "content-digest" "shiso-agent-protocol"\);(.+)$`)
	createdRe = regexp.MustCompile(`^[0-9]{1,12}$`)
	keyIDRe   = regexp.MustCompile(`^"(enroll|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"$`)
	nonceRe   = regexp.MustCompile(`^"[A-Za-z0-9_-]{16,64}"$`)
	sigRe     = regexp.MustCompile(`^sig1=:([A-Za-z0-9+/]{86}==):$`)
)

// Verify applies the nine steps in order and returns the first failure's error code, or ""
// when the request is valid. Parameters are accepted in any order; the base is rebuilt from the
// received Signature-Input verbatim.
func Verify(r Request, s *State) string {
	proto := r.Header.Get("Shiso-Agent-Protocol")
	if !protoRe.MatchString(proto) {
		return "bad_request"
	}
	if v, _ := strconv.Atoi(proto); v < s.Min || v > s.Max {
		return "unsupported_protocol"
	}
	if len(r.Header.Values("Signature")) != 1 || len(r.Header.Values("Signature-Input")) != 1 {
		return "missing_signature"
	}
	input := r.Header.Get("Signature-Input")
	m := inputRe.FindStringSubmatch(input)
	if m == nil {
		return "invalid_signature_input"
	}
	params := map[string]string{}
	for _, kv := range strings.Split(m[1], ";") {
		k, v, ok := strings.Cut(kv, "=")
		if _, dup := params[k]; !ok || dup {
			return "invalid_signature_input"
		}
		params[k] = v
	}
	if len(params) != 5 || !createdRe.MatchString(params["created"]) || !keyIDRe.MatchString(params["keyid"]) ||
		params["alg"] != `"ed25519"` || !nonceRe.MatchString(params["nonce"]) || params["tag"] != `"shiso-agent-v1"` {
		return "invalid_signature_input"
	}
	keyid := strings.Trim(params["keyid"], `"`)
	nonce := strings.Trim(params["nonce"], `"`)

	var pub string
	nonceKey := keyid + ":" + nonce
	if s.KeyFromBody {
		var b struct {
			PublicKey string `json:"public_key"`
		}
		if keyid != "enroll" || json.Unmarshal(r.Body, &b) != nil || b.PublicKey == "" {
			return "unknown_key"
		}
		pub, nonceKey = b.PublicKey, "enroll:"+b.PublicKey+":"+nonce
	} else {
		pub = s.Keys[keyid]
	}
	raw, err := base64.StdEncoding.DecodeString(pub)
	if err != nil || len(raw) != ed25519.PublicKeySize {
		return "unknown_key"
	}
	created, _ := strconv.ParseInt(params["created"], 10, 64)
	if d := s.Now - created; d > 300 || d < -300 {
		return "timestamp_out_of_window"
	}
	sm := sigRe.FindStringSubmatch(r.Header.Get("Signature"))
	if sm == nil {
		return "invalid_signature"
	}
	sig, err := base64.StdEncoding.DecodeString(sm[1])
	if err != nil {
		return "invalid_signature"
	}
	base := `"@method": ` + r.Method + "\n" +
		`"@request-target": ` + r.Target + "\n" +
		`"content-digest": ` + r.Header.Get("Content-Digest") + "\n" +
		`"shiso-agent-protocol": ` + proto + "\n" +
		`"@signature-params": ` + strings.TrimPrefix(input, "sig1=")
	if !ed25519.Verify(ed25519.PublicKey(raw), []byte(base), sig) {
		return "invalid_signature"
	}
	if r.Header.Get("Content-Digest") != signing.ContentDigest(r.Body) {
		return "content_digest_mismatch"
	}
	if s.Revoked[keyid] {
		return "agent_revoked"
	}
	if s.SeenNonces[nonceKey] {
		return "replayed_nonce"
	}
	if s.RecordNonces {
		s.SeenNonces[nonceKey] = true
	}
	return ""
}
