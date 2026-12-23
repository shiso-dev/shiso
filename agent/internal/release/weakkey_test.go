package release

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"testing"
)

// weak are the encodings of the eight points of low order that Go reads, in every spelling. For such a "key"
// anybody can make signatures without a private one.
var weak = []string{
	"0100000000000000000000000000000000000000000000000000000000000000",
	"0100000000000000000000000000000000000000000000000000000000000080",
	"ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
	"ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
	"0000000000000000000000000000000000000000000000000000000000000000",
	"0000000000000000000000000000000000000000000000000000000000000080",
	"26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
	"26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85",
	"c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
	"c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
	"edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
	"edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
	"eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
	"eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
}

func TestAWeakKeyIsNoKey(t *testing.T) {
	for _, text := range weak {
		key, _ := hex.DecodeString(text)
		forged := false // proves that the entry is one, so that a typing error in the list fails here
		for m := byte(0); m < 64; m++ {
			for _, r := range weak {
				sig := make([]byte, ed25519.SignatureSize)
				hex.Decode(sig, []byte(r))
				forged = forged || ed25519.Verify(key, []byte{m}, sig)
			}
		}
		if !forged {
			t.Errorf("%s is not a point of low order", text)
		}
		if _, err := ParseKey(base64.StdEncoding.EncodeToString(key)); err == nil {
			t.Errorf("%s was accepted", text)
		}
	}
}
