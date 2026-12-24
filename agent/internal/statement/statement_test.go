package statement

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/release"
)

type vectorServer struct {
	Keys            []string `json:"keys"`
	Takes           string   `json:"takes"`
	ForServer       bool     `json:"for_server"`
	AgentID         string   `json:"agent_id"`
	MachineID       string   `json:"machine_id"`
	Environment     int64    `json:"environment"`
	EnvironmentKind string   `json:"environment_kind"`
	Service         string   `json:"service"`
	Databases       []string `json:"databases"`
	Separate        bool     `json:"separate"`
	AcceptsRules    bool     `json:"accepts_rules"`
	LastNumber      int64    `json:"last_number"`
	Current         *Current `json:"current"`
}

type vectorCase struct {
	ID        string          `json:"id"`
	Now       time.Time       `json:"now"`
	Server    json.RawMessage `json:"server"` // what differs from the file's own server
	Text      string          `json:"text"`
	Signature string          `json:"signature"`
	Error     *string         `json:"error"`
}

type vectorFile struct {
	Prefix   string `json:"prefix"`
	MaxBytes int    `json:"max_bytes"`
	Keys     map[string]struct {
		Seed   string `json:"test_only_seed_hex"`
		Public string `json:"public_key_base64"`
	} `json:"keys"`
	Server         json.RawMessage `json:"server"`
	Cases          []vectorCase    `json:"cases"`
	ContentNumbers []struct {
		ID      string `json:"id"`
		Entries []struct {
			PathHex string `json:"path_hex"`
			Type    string `json:"type"`
			SHA256  string `json:"sha256"`
		} `json:"entries"`
		ContentNumber *string `json:"content_number"`
	} `json:"content_numbers"`
}

func vectors(t *testing.T) vectorFile {
	t.Helper()
	raw, err := os.ReadFile("../../../docs/protocol/vectors/statements.json")
	if err != nil {
		t.Fatal(err)
	}
	var file vectorFile
	if err := json.Unmarshal(raw, &file); err != nil {
		t.Fatal(err)
	}
	if len(file.Cases) < 100 || len(file.ContentNumbers) < 20 {
		t.Fatalf("only %d cases and %d content numbers", len(file.Cases), len(file.ContentNumbers))
	}
	return file
}

func (f vectorFile) server(t *testing.T, changes json.RawMessage) Server {
	t.Helper()
	var s vectorServer
	for _, layer := range []json.RawMessage{f.Server, changes} { // the second changes the first
		if err := json.Unmarshal(layer, &s); err != nil {
			t.Fatal(err)
		}
	}
	keys := make([]string, 0, len(s.Keys))
	for _, name := range s.Keys {
		keys = append(keys, f.Keys[name].Public)
	}
	return Server{
		Keys: strings.Join(keys, ","), Takes: s.Takes, ForServer: s.ForServer, AgentID: s.AgentID, MachineID: s.MachineID,
		Environment: s.Environment, EnvironmentKind: s.EnvironmentKind, Service: s.Service,
		Separate: s.Separate, AcceptsRules: s.AcceptsRules, Databases: s.Databases, LastNumber: s.LastNumber, Current: s.Current,
	}
}

func (f vectorFile) find(t *testing.T, id string) vectorCase {
	t.Helper()
	for _, c := range f.Cases {
		if c.ID == id {
			return c
		}
	}
	t.Fatalf("no vector %s", id)
	return vectorCase{}
}

func (f vectorFile) sign(t *testing.T, text string) string {
	t.Helper()
	seed, err := hex.DecodeString(f.Keys["shiso"].Seed)
	if err != nil {
		t.Fatal(err)
	}
	return base64.StdEncoding.EncodeToString(ed25519.Sign(ed25519.NewKeyFromSeed(seed), []byte(f.Prefix+text)))
}

func expect(t *testing.T, err error, code string) {
	t.Helper()
	if code == "" {
		if err != nil {
			t.Fatalf("refused: %v", err)
		}
	} else if err == nil {
		t.Fatalf("accepted, must be refused as %s", code)
	} else if got := release.CodeOf(err); got != code {
		t.Fatalf("refused as %s (%v), want %s", got, err, code)
	}
}

func TestVectors(t *testing.T) {
	file := vectors(t)
	for _, c := range file.Cases {
		t.Run(c.ID, func(t *testing.T) {
			_, err := Verify([]byte(c.Text), c.Signature, file.server(t, c.Server), c.Now)
			want := ""
			if c.Error != nil {
				want = *c.Error
			}
			expect(t, err, want)
		})
	}
}

// Every value of a genuine order, changed on the way by whoever carries it: refused here, with no
// SHISO to ask. The places are found by walking the document, so a new field is covered too.
func TestNoValueOfAGenuineOrderCanBeChangedOnTheWay(t *testing.T) {
	file := vectors(t)
	for _, id := range []string{"production-with-code", "first-deploy", "setup-of-deploys", "setup-of-postgresql"} {
		genuine := file.find(t, id)
		server := file.server(t, genuine.Server)
		_, err := Verify([]byte(genuine.Text), genuine.Signature, server, genuine.Now)
		expect(t, err, "")
		places := 0
		forEachChange(t, genuine.Text, func(place, text string) {
			places++
			t.Run(id+"/"+place, func(t *testing.T) {
				_, err := Verify([]byte(text), genuine.Signature, server, genuine.Now)
				expect(t, err, "bad_signature")
			})
		})
		if places < 19 {
			t.Fatalf("%s: only %d places were changed", id, places)
		}
	}
}

// forEachChange calls f with the document once for every value in it, that value changed.
func forEachChange(t *testing.T, text string, f func(place, text string)) {
	t.Helper()
	root, err := canonicaljson.Parse([]byte(text))
	if err != nil {
		t.Fatal(err)
	}
	var walk func(place string, value any, set func(any))
	emit := func(place string, set func(any), old, changed any) {
		set(changed)
		out, err := canonicaljson.Marshal(root)
		if err != nil {
			t.Fatal(err)
		}
		set(old)
		f(place, string(out))
	}
	walk = func(place string, value any, set func(any)) {
		switch v := value.(type) {
		case map[string]any:
			for name, inner := range v {
				walk(place+"."+name, inner, func(x any) { v[name] = x })
			}
		case []any:
			emit(place+"(one more)", set, v, append(append([]any{}, v...), "zzz"))
			emit(place+"(none)", set, v, []any{"zzz"})
			for i, inner := range v {
				walk(fmt.Sprintf("%s[%d]", place, i), inner, func(x any) { v[i] = x })
			}
		case string:
			emit(place, set, v, "x"+v)
		case int64:
			emit(place, set, v, v+1)
		case bool:
			emit(place, set, v, !v)
		case nil:
			emit(place, set, v, map[string]any{"commit": "f"})
		default:
			t.Fatalf("%s: a %T is not changed by this test", place, value)
		}
	}
	walk("", root, func(any) {})
}

func TestWhatWasSignedIsWhatTheJobGets(t *testing.T) {
	file := vectors(t)
	for _, c := range file.Cases {
		if c.Error != nil {
			continue
		}
		s, err := Verify([]byte(c.Text), c.Signature, file.server(t, c.Server), c.Now)
		expect(t, err, "")
		raw, err := json.Marshal(s)
		if err != nil {
			t.Fatal(err)
		}
		again, err := canonicaljson.Canonicalize(raw)
		if err != nil || string(again) != c.Text {
			t.Errorf("%s: the job would get %s (%v), signed was %s", c.ID, again, err, c.Text)
		}
	}
}

// A server that forgot to fill in a fact refuses: no fact has a value that means yes by itself.
func TestAForgottenFactRefuses(t *testing.T) {
	file := vectors(t)
	genuine := file.find(t, "development-by-rule")
	full := file.server(t, genuine.Server)
	_, err := Verify([]byte(genuine.Text), genuine.Signature, full, genuine.Now)
	expect(t, err, "")
	for name, forget := range map[string]func(*Server){
		"keys":         func(s *Server) { s.Keys = "" },
		"takes":        func(s *Server) { s.Takes = "" },
		"agent":        func(s *Server) { s.AgentID = "" },
		"machine":      func(s *Server) { s.MachineID = "" },
		"environment":  func(s *Server) { s.Environment = 0 },
		"kind":         func(s *Server) { s.EnvironmentKind = "" },
		"service":      func(s *Server) { s.Service = "" },
		"databases":    func(s *Server) { s.Databases = nil },
		"separate":     func(s *Server) { s.Separate = false },
		"rules":        func(s *Server) { s.AcceptsRules = false },
		"current":      func(s *Server) { s.Current = nil },
		"current name": func(s *Server) { s.Current = &Current{Packages: full.Current.Packages} },
		"packages":     func(s *Server) { s.Current = &Current{Name: full.Current.Name} },
		"everything":   func(s *Server) { *s = Server{} },
	} {
		t.Run(name, func(t *testing.T) {
			server := full
			forget(&server)
			if _, err := Verify([]byte(genuine.Text), genuine.Signature, server, genuine.Now); err == nil {
				t.Fatal("accepted")
			}
		})
	}
}

// 0 is an environment in one order only, and never the value of a fact that nobody filled in.
func TestAForgottenEnvironmentIsNotTheServer(t *testing.T) {
	file := vectors(t)
	genuine := file.find(t, "setup-of-a-web-proxy")
	server := file.server(t, genuine.Server)
	_, err := Verify([]byte(genuine.Text), genuine.Signature, server, genuine.Now)
	expect(t, err, "")
	server.ForServer = false
	_, err = Verify([]byte(genuine.Text), genuine.Signature, server, genuine.Now)
	expect(t, err, "wrong_environment")
}

func TestAKeyThatIsNoKeyOpensNothing(t *testing.T) {
	file := vectors(t)
	genuine := file.find(t, "production-with-code")
	good := file.Keys["shiso"].Public
	for name, keys := range map[string]string{
		"empty": "", "zero": base64.StdEncoding.EncodeToString(make([]byte, 32)), "short": "AAAA",
		"good and an empty place": good + ",", "three": good + "," + good + "," + good, "text": "none",
	} {
		t.Run(name, func(t *testing.T) {
			server := file.server(t, genuine.Server)
			server.Keys = keys
			_, err := Verify([]byte(genuine.Text), genuine.Signature, server, genuine.Now)
			expect(t, err, "no_key")
		})
	}
}

func TestTheSizeIsLimited(t *testing.T) {
	file := vectors(t)
	genuine := file.find(t, "production-with-code")
	server := file.server(t, genuine.Server)
	sized := func(size int) string {
		names := []string{}
		text := func() string {
			return strings.Replace(genuine.Text, `["sale_acme","stock_acme"]`, `["`+strings.Join(names, `","`)+`"]`, 1)
		}
		for i := 0; len(text())+60 < size; i++ {
			names = append(names, fmt.Sprintf("module_%05d", i))
		}
		names = append(names, "z")
		names[len(names)-1] += strings.Repeat("z", size-len(text()))
		return text()
	}
	atLimit, over := sized(file.MaxBytes), sized(file.MaxBytes+1)
	if len(atLimit) != file.MaxBytes || len(over) != file.MaxBytes+1 {
		t.Fatalf("the test texts have %d and %d bytes", len(atLimit), len(over))
	}
	_, err := Verify([]byte(atLimit), file.sign(t, atLimit), server, genuine.Now)
	expect(t, err, "")
	_, err = Verify([]byte(over), file.sign(t, over), server, genuine.Now)
	expect(t, err, "bad_statement")
}

// What is refused is told by its place, never by its value: the text can come from an attacker.
func TestARefusalDoesNotRepeatTheText(t *testing.T) {
	file := vectors(t)
	genuine := file.find(t, "production-with-code")
	text := strings.Replace(genuine.Text, `"sale_acme"`, `"PLANTED-value"`, 1)
	_, err := Verify([]byte(text), file.sign(t, text), file.server(t, genuine.Server), genuine.Now)
	expect(t, err, "bad_statement")
	if strings.Contains(err.Error(), "PLANTED") {
		t.Fatalf("the refusal repeats the value: %v", err)
	}
}

func TestContentNumbers(t *testing.T) {
	for _, c := range vectors(t).ContentNumbers {
		t.Run(c.ID, func(t *testing.T) {
			files := []File{}
			for _, e := range c.Entries {
				path, err := hex.DecodeString(e.PathHex)
				if err != nil {
					t.Fatal(err)
				}
				files = append(files, File{Path: string(path), Type: e.Type, SHA256: e.SHA256})
			}
			got, err := ContentNumber(files)
			switch {
			case c.ContentNumber == nil && release.CodeOf(err) != "bad_content":
				t.Fatalf("not refused as bad_content: %q, %v", got, err)
			case c.ContentNumber != nil && (err != nil || got != *c.ContentNumber):
				t.Fatalf("got %q, %v; want %s", got, err, *c.ContentNumber)
			}
		})
	}
}
