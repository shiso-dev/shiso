// Package signing builds and signs agent requests exactly as docs/protocol/agent-v1.md
// sections 4.1 to 4.3 say: an RFC 9421 signature "sig1" over four components, Ed25519, plus an
// RFC 9530 Content-Digest. Only crypto/ed25519 and crypto/sha256 are used; no HTTP-signature
// library can reproduce the vectors (protocol Appendix A).
package signing

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"strconv"
)

const (
	Label  = "sig1"
	Alg    = "ed25519"
	Tag    = "shiso-agent-v1"
	Enroll = "enroll" // the keyid of POST /agent/v1/enroll

	// Components is the covered-component list, in the order the protocol fixes.
	Components = `("@method" "@request-target" "content-digest" "shiso-agent-protocol")`
)

var (
	keyIDRe = regexp.MustCompile(`^(enroll|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$`)
	nonceRe = regexp.MustCompile(`^[A-Za-z0-9_-]{16,64}$`)
	protoRe = regexp.MustCompile(`^[1-9][0-9]{0,4}$`)
)

// Params are the three variable signature parameters; alg and tag are constants.
type Params struct {
	KeyID   string
	Created int64 // Unix seconds on the agent's skew-corrected clock
	Nonce   string
}

// String is the @signature-params value: the component list followed by the five parameters
// in the order signers MUST emit them: created, keyid, alg, nonce, tag.
func (p Params) String() string {
	return Components + ";created=" + strconv.FormatInt(p.Created, 10) +
		`;keyid="` + p.KeyID + `";alg="` + Alg + `";nonce="` + p.Nonce + `";tag="` + Tag + `"`
}

// ContentDigest is "sha-256=:<base64 of SHA-256(body)>:"; an empty body gives the digest of "".
func ContentDigest(body []byte) string {
	sum := sha256.Sum256(body)
	return "sha-256=:" + base64.StdEncoding.EncodeToString(sum[:]) + ":"
}

// Base is the RFC 9421 section 2.5 signature base: LF-joined lines, no trailing LF.
// sigParams is the @signature-params value (everything after "sig1=" in Signature-Input).
func Base(method, target, contentDigest, protocol, sigParams string) string {
	return `"@method": ` + method + "\n" +
		`"@request-target": ` + target + "\n" +
		`"content-digest": ` + contentDigest + "\n" +
		`"shiso-agent-protocol": ` + protocol + "\n" +
		`"@signature-params": ` + sigParams
}

// Signed is the outcome of Sign: the header values and the base they were computed from.
type Signed struct {
	ContentDigest  string
	Protocol       string
	SignatureInput string // "sig1=" + Params.String()
	Signature      string // "sig1=:<base64>:"
	Base           string
}

// Sign signs one request. method is upper case; target is the request line target exactly as
// sent (path and optional ?query, no percent-encoding changes); protocol is the decimal
// Shiso-Agent-Protocol value. The pure Ed25519 signature is over the UTF-8 bytes of the base.
func Sign(key ed25519.PrivateKey, p Params, method, target string, body []byte, protocol string) (Signed, error) {
	switch {
	case len(key) != ed25519.PrivateKeySize:
		return Signed{}, errors.New("signing: not an Ed25519 private key")
	case !keyIDRe.MatchString(p.KeyID):
		return Signed{}, fmt.Errorf("signing: keyid %q is neither a UUID nor %q", p.KeyID, Enroll)
	case !nonceRe.MatchString(p.Nonce):
		return Signed{}, errors.New("signing: nonce must match [A-Za-z0-9_-]{16,64}")
	case !protoRe.MatchString(protocol):
		return Signed{}, fmt.Errorf("signing: protocol %q is not a positive integer", protocol)
	case p.Created < 0 || p.Created > 999999999999:
		return Signed{}, errors.New("signing: created must have 1 to 12 digits")
	}
	params := p.String()
	digest := ContentDigest(body)
	base := Base(method, target, digest, protocol, params)
	sig := base64.StdEncoding.EncodeToString(ed25519.Sign(key, []byte(base)))
	return Signed{
		ContentDigest:  digest,
		Protocol:       protocol,
		SignatureInput: Label + "=" + params,
		Signature:      Label + "=:" + sig + ":",
		Base:           base,
	}, nil
}

// RotationMessage is what the new key signs in a key rotation (section 6.5): LF-joined lines, no
// trailing LF. It names the agent and both keys, so a proof fits no other rotation.
func RotationMessage(agentID, oldPublicKey, newPublicKey string) string {
	return "shiso-agent-key-rotation-v1\n" + agentID + "\n" + oldPublicKey + "\n" + newPublicKey
}

// RotationProof is the new key's signature over RotationMessage, as standard Base64.
func RotationProof(newKey ed25519.PrivateKey, message string) string {
	return base64.StdEncoding.EncodeToString(ed25519.Sign(newKey, []byte(message)))
}

// SetHeaders writes the four request headers.
func (s Signed) SetHeaders(h http.Header) {
	h.Set("Content-Digest", s.ContentDigest)
	h.Set("Shiso-Agent-Protocol", s.Protocol)
	h.Set("Signature-Input", s.SignatureInput)
	h.Set("Signature", s.Signature)
}

// NewNonce returns 16 random bytes as URL-safe Base64 without padding (22 characters).
func NewNonce() (string, error) {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(b), nil
}
