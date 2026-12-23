package signing_test

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"os"
	"regexp"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/signing"
	"github.com/shiso-dev/shiso/agent/internal/signing/signingtest"
)

type vectors struct {
	Keys map[string]struct {
		Seed string `json:"test_only_seed_hex"`
		Pub  string `json:"public_key_base64"`
	} `json:"keys"`
	Cases []struct {
		ID     string `json:"id"`
		Signer struct {
			Key     string `json:"key"`
			KeyID   string `json:"keyid"`
			Created int64  `json:"created"`
			Nonce   string `json:"nonce"`
		} `json:"signer"`
		Request struct {
			Method  string            `json:"method"`
			Target  string            `json:"target"`
			Headers map[string]string `json:"headers"`
			Body    string            `json:"body"`
		} `json:"request"`
		Expected struct {
			Base      string `json:"signature_base"`
			Signature string `json:"signature"`
		} `json:"expected"`
		Verifier struct {
			Now        int64                  `json:"now"`
			Registered map[string]string      `json:"registered_keys"`
			SeenNonces []string               `json:"seen_nonces"`
			Revoked    []string               `json:"revoked_keyids"`
			Supported  struct{ Min, Max int } `json:"supported_protocol"`
			KeySource  string                 `json:"key_source"`
		} `json:"verifier"`
		Verdict string `json:"verdict"`
		Error   string `json:"error"`
	} `json:"cases"`
	KeyRotation struct {
		AgentID string `json:"agent_id"`
		OldKey  string `json:"old_key"`
		NewKey  string `json:"new_key"`
		Message string `json:"message"`
		Proof   string `json:"proof"`
	} `json:"key_rotation"`
}

func load(t *testing.T) vectors {
	t.Helper()
	raw, err := os.ReadFile("../../../docs/protocol/vectors/signing.json")
	if err != nil {
		t.Fatal(err)
	}
	var v vectors
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	return v
}

func TestTheKeyRotationVector(t *testing.T) {
	v := load(t)
	r := v.KeyRotation
	keys := map[string]ed25519.PrivateKey{}
	for _, name := range []string{r.OldKey, r.NewKey} {
		seed, _ := hex.DecodeString(v.Keys[name].Seed)
		keys[name] = ed25519.NewKeyFromSeed(seed)
	}
	public := func(name string) string {
		return base64.StdEncoding.EncodeToString(keys[name].Public().(ed25519.PublicKey))
	}
	message := signing.RotationMessage(r.AgentID, public(r.OldKey), public(r.NewKey))
	if message != r.Message || signing.RotationProof(keys[r.NewKey], message) != r.Proof || r.Proof == "" {
		t.Fatalf("message %q, proof %q", message, signing.RotationProof(keys[r.NewKey], message))
	}
}

func TestVectors(t *testing.T) {
	v := load(t)
	if len(v.Cases) != 20 {
		t.Fatalf("expected the 20 signing vectors, got %d", len(v.Cases))
	}
	signerCompared := 0
	for _, c := range v.Cases {
		t.Run(c.ID, func(t *testing.T) {
			seed, _ := hex.DecodeString(v.Keys[c.Signer.Key].Seed)
			key := ed25519.NewKeyFromSeed(seed)
			header := http.Header{}
			for k, val := range c.Request.Headers {
				header.Set(k, val)
			}
			body := []byte(c.Request.Body)

			// Signer: byte for byte wherever the vector was built the way a conforming signer
			// builds it (canonical parameter order, digest of the body that is sent).
			target := c.Request.Target
			if c.ID == "tampered-target" {
				target = "/agent/v1/tasks/next" // what was signed; the request then arrives with ?x=1
			}
			s, err := signing.Sign(key, signing.Params{KeyID: c.Signer.KeyID, Created: c.Signer.Created, Nonce: c.Signer.Nonce},
				c.Request.Method, target, body, c.Request.Headers["Shiso-Agent-Protocol"])
			switch {
			case c.ID == "missing-signature" || c.ID == "content-digest-not-covered" || c.ID == "tampered-body":
				// not a conforming signer's output: no signature, three components, or a digest of a
				// body that was altered after signing; the verifier verdict below covers them
			case err != nil:
				t.Fatalf("Sign: %v", err)
			case c.ID != "param-order-any":
				signerCompared++
				if s.SignatureInput != c.Request.Headers["Signature-Input"] || s.ContentDigest != c.Request.Headers["Content-Digest"] {
					t.Fatalf("headers\n got %q / %q\nwant %q / %q", s.SignatureInput, s.ContentDigest,
						c.Request.Headers["Signature-Input"], c.Request.Headers["Content-Digest"])
				}
				if s.Base != c.Expected.Base {
					t.Fatalf("signature base\n got %q\nwant %q", s.Base, c.Expected.Base)
				}
				if got := strings.TrimSuffix(strings.TrimPrefix(s.Signature, "sig1=:"), ":"); got != c.Expected.Signature {
					t.Fatalf("signature %s, want %s", got, c.Expected.Signature)
				}
				if s.Signature != c.Request.Headers["Signature"] {
					t.Fatalf("Signature header %s, want %s", s.Signature, c.Request.Headers["Signature"])
				}
			case c.ID == "param-order-any":
				// Non-canonical parameter order: only a verifier must handle it. The base is the
				// verbatim Signature-Input remainder.
				params := strings.TrimPrefix(c.Request.Headers["Signature-Input"], "sig1=")
				if got := signing.Base(c.Request.Method, c.Request.Target, c.Request.Headers["Content-Digest"], "1", params); got != c.Expected.Base {
					t.Fatalf("verbatim base\n got %q\nwant %q", got, c.Expected.Base)
				}
			}

			// Verifier verdict.
			st := &signingtest.State{
				Now: c.Verifier.Now, Keys: c.Verifier.Registered, SeenNonces: map[string]bool{}, Revoked: map[string]bool{},
				Min: c.Verifier.Supported.Min, Max: c.Verifier.Supported.Max, KeyFromBody: c.Verifier.KeySource == "body.public_key",
			}
			for _, n := range c.Verifier.SeenNonces {
				st.SeenNonces[n] = true
			}
			for _, r := range c.Verifier.Revoked {
				st.Revoked[r] = true
			}
			got := signingtest.Verify(signingtest.Request{Method: c.Request.Method, Target: c.Request.Target, Header: header, Body: body}, st)
			want := c.Error
			if c.Verdict == "valid" {
				want = ""
			}
			if got != want {
				t.Fatalf("verdict %q, want %q", got, want)
			}
		})
	}
	// Every canonical vector (all but param-order-any and the cases that tamper with the
	// request after signing or sign something else) must have been compared byte for byte.
	if signerCompared != 16 {
		t.Fatalf("only %d vectors compared against the signer", signerCompared)
	}
	t.Logf("signer compared byte for byte on %d of %d vectors", signerCompared, len(v.Cases))
}

func TestSignRefusesWhatTheProtocolForbids(t *testing.T) {
	_, key, _ := ed25519.GenerateKey(nil)
	good := signing.Params{KeyID: "00000000-0000-4000-8000-00000000000a", Created: 1792584000, Nonce: "vector-nonce-0001-aaaa"}
	if _, err := signing.Sign(key, good, "GET", "/agent/v1/tasks/next", nil, "1"); err != nil {
		t.Fatal(err)
	}
	for name, mutate := range map[string]func(*signing.Params, *string){
		"keyid with a quote": func(p *signing.Params, _ *string) { p.KeyID = `x"; alg="none` },
		"short nonce":        func(p *signing.Params, _ *string) { p.Nonce = "short" },
		"nonce with quote":   func(p *signing.Params, _ *string) { p.Nonce = `aaaaaaaaaaaaaaaa"` },
		"protocol zero":      func(_ *signing.Params, pr *string) { *pr = "0" },
		"protocol padded":    func(_ *signing.Params, pr *string) { *pr = "01" },
		"negative created":   func(p *signing.Params, _ *string) { p.Created = -1 },
	} {
		p, proto := good, "1"
		mutate(&p, &proto)
		if _, err := signing.Sign(key, p, "GET", "/x", nil, proto); err == nil {
			t.Errorf("%s: Sign must fail", name)
		}
	}
	if _, err := signing.Sign(key[:10], good, "GET", "/x", nil, "1"); err == nil {
		t.Error("short key: Sign must fail")
	}
}

func TestNonceShape(t *testing.T) {
	re := regexp.MustCompile(`^[A-Za-z0-9_-]{22}$`)
	seen := map[string]bool{}
	for i := 0; i < 100; i++ {
		n, err := signing.NewNonce()
		if err != nil || !re.MatchString(n) || seen[n] {
			t.Fatalf("bad or repeated nonce %q (%v)", n, err)
		}
		seen[n] = true
	}
}
