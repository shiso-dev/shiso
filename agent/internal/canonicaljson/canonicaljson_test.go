package canonicaljson

import (
	"bytes"
	"encoding/json"
	"os"
	"strings"
	"testing"
)

type vectorFile struct {
	Cases []struct {
		ID        string          `json:"id"`
		Value     json.RawMessage `json:"value"`
		Canonical string          `json:"canonical"`
		SHA256    string          `json:"sha256"`
		JSONText  string          `json:"json_text"`
		Valid     bool            `json:"valid"`
	} `json:"cases"`
}

func TestVectors(t *testing.T) {
	raw, err := os.ReadFile("../../../docs/protocol/vectors/canonical-json.json")
	if err != nil {
		t.Fatal(err)
	}
	var vf vectorFile
	if err := json.Unmarshal(raw, &vf); err != nil {
		t.Fatal(err)
	}
	if len(vf.Cases) < 14 {
		t.Fatalf("expected the 14 canonical-json vectors, got %d", len(vf.Cases))
	}
	for _, c := range vf.Cases {
		t.Run(c.ID, func(t *testing.T) {
			if !c.Valid {
				if v, err := Parse([]byte(c.JSONText)); err == nil {
					t.Fatalf("%s must be refused, parsed as %#v", c.JSONText, v)
				}
				return
			}
			v, err := Parse(c.Value)
			if err != nil {
				t.Fatal(err)
			}
			got, err := Marshal(v)
			if err != nil {
				t.Fatal(err)
			}
			if string(got) != c.Canonical {
				t.Fatalf("canonical mismatch\n got %q\nwant %q", got, c.Canonical)
			}
			sum, err := ArgsSHA256(v)
			if err != nil {
				t.Fatal(err)
			}
			if sum != c.SHA256 {
				t.Fatalf("sha256 %s, want %s", sum, c.SHA256)
			}
		})
	}
}

// encoding/json is not canonical: this documents why the package does not use it.
func TestEncodingJSONIsNotCanonical(t *testing.T) {
	var buf bytes.Buffer
	_ = json.NewEncoder(&buf).Encode("<&> ")
	if strings.Contains(buf.String(), "<") {
		t.Fatal("encoding/json no longer escapes HTML; revisit the package comment")
	}
}

func TestRefusals(t *testing.T) {
	deep := strings.Repeat("[", MaxDepth+1) + strings.Repeat("]", MaxDepth+1)
	ok := strings.Repeat("[", MaxDepth) + strings.Repeat("]", MaxDepth)
	cases := map[string]struct {
		in   string
		fail bool
	}{
		"lone high surrogate":  {`{"a":"\ud83d"}`, true},
		"lone low surrogate":   {`{"a":"\ude00"}`, true},
		"swapped surrogates":   {`{"a":"\ude00\ud83d"}`, true},
		"minus zero":           {`{"a":-0}`, true},
		"leading zero":         {`{"a":01}`, true},
		"raw control char":     {"{\"a\":\"\x01\"}", true},
		"invalid utf-8":        {"{\"a\":\"\xff\"}", true},
		"trailing data":        {`{} {}`, true},
		"depth 17":             {deep, true},
		"depth 16":             {ok, false},
		"escaped slash":        {`{"a":"\/"}`, false},
		"surrogate pair":       {`{"a":"😀"}`, false},
		"duplicate nested key": {`{"a":{"b":1,"b":2}}`, true},
		"negative bound":       {`[-9007199254740991]`, false},
		"below negative bound": {`[-9007199254740992]`, true},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := Parse([]byte(c.in))
			if (err != nil) != c.fail {
				t.Fatalf("Parse(%q) error = %v, want failure %v", c.in, err, c.fail)
			}
		})
	}
}

func TestMarshalRejectsWhatItCannotWrite(t *testing.T) {
	for _, v := range []any{1.5, int64(MaxInt + 1), "\xff", map[string]any{"a": float64(1)}} {
		if _, err := Marshal(v); err == nil {
			t.Fatalf("Marshal(%#v) must fail", v)
		}
	}
}
