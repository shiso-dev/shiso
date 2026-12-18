package release

import (
	"crypto/ed25519"
	"encoding/base64"
	"errors"
	"testing"
)

func b64(k ed25519.PublicKey) string { return base64.StdEncoding.EncodeToString(k) }

// REL-12: the compiled-in text may hold the current key and an offline spare, comma separated.
func TestParseKeysAcceptsOneOrTwoKeys(t *testing.T) {
	a, _ := newKey(t)
	b, _ := newKey(t)
	for text, want := range map[string]int{b64(a): 1, b64(a) + "," + b64(b): 2, b64(a) + " , " + b64(b) + "\n": 2} {
		keys, err := ParseKeys(text)
		if err != nil || len(keys) != want {
			t.Fatalf("ParseKeys(%q) = %d keys, %v; want %d", text, len(keys), err, want)
		}
		if !keys[0].Equal(a) || (want == 2 && !keys[1].Equal(b)) {
			t.Fatalf("ParseKeys(%q) changed the order or the bytes", text)
		}
	}
}

func TestParseKeysRefusesAnythingElse(t *testing.T) {
	a, _ := newKey(t)
	b, _ := newKey(t)
	c, _ := newKey(t)
	zero := base64.StdEncoding.EncodeToString(make([]byte, 32))
	for _, text := range []string{
		"", ",", b64(a) + ",", "," + b64(a),
		b64(a) + "," + b64(b) + "," + b64(c), // two keys at most: a spare, not a committee
		b64(a) + ",UNSET-PLACEHOLDER-NOT-A-KEY",
		b64(a) + "," + zero, // a weak key in the second place is as bad as in the first
		zero + "," + b64(a),
	} {
		if _, err := ParseKeys(text); !errors.Is(err, ErrNoKey) {
			t.Errorf("ParseKeys(%q) = %v, want ErrNoKey", text, err)
		}
	}
}
