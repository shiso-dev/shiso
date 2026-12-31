package deploy

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"os"
	"os/exec"
	"slices"
	"strings"
	"testing"
)

const planted = "planted-secret"

// Real layouts: the Debian package, a source installation, the official image.
const (
	debianConf = "[options]\n; This is the password that allows database operations:\n; admin_passwd = admin\ndb_host = False\ndb_port = False\ndb_user = odoo\ndb_password = planted-secret\naddons_path = /usr/lib/python3/dist-packages/odoo/addons\ndefault_productivity_apps = True\n"
	sourceConf = "[options]\r\n   ; planted-secret\r\n\r\nadmin_passwd = $pbkdf2-sha512$planted-secret\r\ndb_name=prod\r\nAddons_Path =/opt/odoo/addons,\r\n    /opt/odoo/enterprise ,\r\n\r\n    # /opt/old,\r\n\t/opt/custom\r\n; the end\r\nworkers: 4"
	imageConf  = "[options]\naddons_path = /mnt/extra-addons\ndata_dir = /var/lib/odoo\n; admin_passwd = admin\n; csv_internal_sep = ,\n; db_maxconn = 64\n; db_name = False\n"
)

type confCase struct {
	what, text string
	stricter   bool // SHISO refuses what Python reads, because another version or encoding of Python reads something else
}

var confCases = []confCase{
	{"the Debian package", debianConf, false},
	{"a source installation", sourceConf, false},
	{"the official image", imageConf, false},
	{"a colon", "[options]\naddons_path: /a,/b\nx : y = z\nu = v : w\n", false},
	{"other sections", "[a]\nk = 1\n[options]\nk = 2\naddons_path = /a\n[Options]\naddons_path = /b\nk = 3\n[ options ]\nk = 4\n", false},
	{"DEFAULT", "[DEFAULT]\nadmin_passwd = planted-secret\naddons_path = /d\n[options]\nk = 1\n", false},
	{"DEFAULT and options", "[options]\naddons_path = /a\n[DEFAULT]\naddons_path = /d\nk = 1\n", false},
	{"default in small letters", "[default]\naddons_path = /d\n[options]\nk = 1\n", false},
	{"upper case", "[options]\nADDONS_PATH = /a\nDb_Password = Planted-Secret\n", false},
	{"all indented", "  [options]\n  a = 1\n  b = 2\n    more\n  c = 3\n", false},
	{"deeper after a header", "[options]\n    a = 1\n  b = 2\nc = 3\n", false},
	{"a section that goes on with a value", "[options]\na = 1\n  [b]\n  c = 2\n", false},
	{"an option that goes on with a value", "[options]\naddons_path = /a,\n  db_password = planted-secret\n", false},
	{"blank lines and comments in a value", "[options]\na = 1\n\n  2\n# x\n  ; y\n\n\n  3\n\n\nb = 4\n", false},
	{"a comment behind a value", "[options]\na = 1 # x\nb = 2 ; y\nc = #\n", false},
	{"a value on the next line", "[options]\naddons_path =\n  /a,\n  /b\nb = 1\n", false},
	{"empty values", "[options]\na =\nb:\nc = \t \n\nd=\n", false},
	{"blanks", "[options]  \n\ta\t=\t1\t \n\tb c = 2\n \t \n", false},
	{"text behind a header", "[options] ; x\na = 1\n", false},
	{"percent and dollar", "[options]\na = %(b)s %%\nb = $x ${y}\n", false},
	{"no line end", "[options]\na = 1", false},
	{"other letters", "[options]\n# déjà vu\na = é漢字\naddons_path = /opt/é\n", false},
	{"a no-break space in a comment", "[options]\n# \u00a0\u2028x\na = 1\n", false},
	{"a value of brackets", "[options]\na = [x]\nb = ]\n", false},

	{"twice", "[options]\na = 1\na = 2\n", false},
	{"twice in other letters", "[options]\naddons_path = /a\nADDONS_PATH = /b\n", false},
	{"twice with a colon", "[options]\na = 1\na: 2\n", false},
	{"twice in another section", "[options]\na = 1\n[b]\nc = 1\nc = 2\n", false},
	{"twice below DEFAULT", "[DEFAULT]\nc = 1\nc = 2\n[options]\na = 1\n", false},
	{"a section twice", "[options]\na = 1\n[b]\n[options]\nb = 1\n", false},
	{"no header", "a = 1\n[options]\n", false},
	{"no sign", "[options]\na\n", false},
	{"no sign in another section", "[b]\nx y\n[options]\na = 1\n", false},
	{"no name", "[options]\n= 1\n", false},
	{"no options", "[Options]\naddons_path = /a\n", false},
	{"empty", "", false},
	{"a byte order mark", "\ufeff[options]\na = 1\n", false},
	{"not UTF-8", "[options]\na = \xe9\n", false},
	{"a header that is not closed", "[options\na = 1\n", false},
	{"an empty header", "[]\n[options]\na = 1\n", false},

	{"DEFAULT twice", "[DEFAULT]\na = 1\n[DEFAULT]\nb = 1\n[options]\nc = 1\n", true},
	{"two brackets", "[options]x]\na = 1\n[options]\nb = 1\n", true},
	{"a bracket in a name", "[options]\n[x = 1\n", true},
	{"a lone carriage return", "[options]\na = 1\rb = 2\n", true},
	{"one in a comment", "[options]\n# a\rb = 2\n", true},
	{"one at the end", "[options]\na = 1\r", true},
	{"a no-break space", "[options]\na = 1\u00a0\n", true},
	{"one before a comment", "[options]\n\u00a0# x\n", true},
	{"one alone", "[options]\na = 1\n\u00a0\n", true},
	{"a line separator", "[options]\na = 1\u2028b = 2\n", true},
	{"control characters", "[options]\na = 1\x1c\n\x0cb = 2\n", true},
	{"a zero byte", "[options]\na = \x00\n", true},
	{"other letters in a name", "[options]\nİ = 1\n", true},
}

// python reads each text from a file as Odoo does, and answers with every option of every section, those of [options]
// with what [DEFAULT] adds; null when it refuses, or there is no [options].
func python(t *testing.T, texts []string) []map[string]map[string]string {
	t.Helper()
	dir := t.TempDir()
	for i, text := range texts {
		os.WriteFile(fmt.Sprintf("%s/%d", dir, i), []byte(text), 0o600)
	}
	cmd := exec.Command("python3", "-I", "-X", "utf8", "-c", `
import configparser, json, sys
all = []
for i in range(int(sys.argv[2])):
    p = configparser.RawConfigParser()
    try:
        p.read([f"{sys.argv[1]}/{i}"])
        p.items("options")
        all.append({s: dict(p.items(s)) for s in p.sections()})
    except (configparser.Error, UnicodeDecodeError):
        all.append(None)
json.dump(all, sys.stdout)`, dir, fmt.Sprint(len(texts)))
	cmd.Stderr = os.Stderr
	out, err := cmd.Output()
	var all []map[string]map[string]string
	if err != nil || json.Unmarshal(out, &all) != nil || len(all) != len(texts) {
		t.Fatalf("Python has to read the same files: %v, %d answers", err, len(all))
	}
	return all
}

// items is c in the form of python.
func (c *odooConf) items() map[string]map[string]string {
	all := map[string]map[string]string{}
	for _, s := range c.sections {
		if s != "DEFAULT" {
			all[s] = map[string]string{}
		}
	}
	for _, fromDefault := range []bool{true, false} {
		for _, o := range c.options {
			for s := range all {
				if fromDefault && o.section == "DEFAULT" || !fromDefault && o.section == s {
					all[s][o.name] = o.value
				}
			}
		}
	}
	return all
}

// Rule 6. Either both read the same, letter for letter, or SHISO refuses.
func TestTheReaderAgreesWithPython(t *testing.T) {
	var texts []string
	for _, c := range confCases {
		texts = append(texts, c.text)
	}
	for i, want := range python(t, texts) {
		c := confCases[i]
		got, err := parseConf([]byte(c.text))
		switch {
		case c.stricter:
			if err == nil {
				t.Errorf("%s: accepted", c.what)
			}
		case (err == nil) != (want != nil):
			t.Errorf("%s: SHISO says %v, Python reads %v", c.what, err, want)
		case err == nil && fmt.Sprint(got.items()) != fmt.Sprint(want):
			t.Errorf("%s: SHISO reads %q, Python %q", c.what, got.items(), want)
		}
		if err != nil && strings.Contains(err.Error(), planted) {
			t.Errorf("%s: %v", c.what, err)
		}
	}
}

// The same for files that nobody thought of, put together from pieces that have a meaning.
func TestTheReaderAgreesWithPythonOnAnyFile(t *testing.T) {
	pieces := []string{"[options]", "[options]", "[DEFAULT]", "[b]", "[", "]", "a", "b", "addons_path", "ADDONS_PATH", "=", "=", ":", " ", "  ", "\t", "\n", "\n", "\n", "\n", "\r\n", "\r", "#", ";", "/x", ",", "é", "\u00a0", "\x1c", "\x85", "%", "1"}
	r := rand.New(rand.NewPCG(1, 2))
	var texts []string
	for range 6000 {
		text := "[options]\n"
		for range r.IntN(24) {
			text += pieces[r.IntN(len(pieces))]
		}
		texts = append(texts, text)
	}
	for range 6000 { // whole lines, so that more of them can be read
		text := "[options]\n"
		for i := range 1 + r.IntN(8) {
			text += strings.Repeat(" ", r.IntN(3)) + []string{"", "# c", "/x,", "[b]", fmt.Sprintf("k%d = %d", i, i), "Addons_Path = /a", fmt.Sprintf("j%d:", i)}[r.IntN(7)] + []string{"\n", "\n", " \r\n"}[r.IntN(3)]
		}
		texts = append(texts, text)
	}
	read, edited := 0, 0
	var changed []string
	for i, want := range python(t, texts) {
		c, err := parseConf([]byte(texts[i]))
		if err != nil {
			continue
		}
		read++
		if fmt.Sprint(c.items()) != fmt.Sprint(want) {
			t.Fatalf("%q: SHISO reads %q, Python %q", texts[i], c.items(), want)
		}
		if c.addons() != nil {
			edited++
			text, _, _, err := c.with([]string{"/new", "/a"})
			if err != nil {
				t.Fatalf("%q: %v", texts[i], err)
			}
			want["options"]["addons_path"] = "/new,/a"
			changed = append(changed, string(text), fmt.Sprint(want))
		}
	}
	var after []string
	for i := 0; i < len(changed); i += 2 {
		after = append(after, changed[i])
	}
	for i, got := range python(t, after) {
		if fmt.Sprint(got) != changed[2*i+1] {
			t.Fatalf("%q: Python reads %q, want %s", after[i], got, changed[2*i+1])
		}
	}
	t.Logf("%d files, %d of them read, %d changed", len(texts), read, edited)
	if read < 2000 || edited < 500 {
		t.Error("too few files that say something")
	}
}

// Rule 5.
func TestOnlyTheValueChanges(t *testing.T) {
	for what, c := range map[string][2]string{
		"one line":           {debianConf, strings.Replace(debianConf, "/usr/lib/python3/dist-packages/odoo/addons", "/new,/old x", 1)},
		"several lines":      {sourceConf, "[options]\r\n   ; planted-secret\r\n\r\nadmin_passwd = $pbkdf2-sha512$planted-secret\r\ndb_name=prod\r\nAddons_Path =/new,/old x\r\n\r\n    # /opt/old,\r\n; the end\r\nworkers: 4"},
		"at the end":         {"[options]\naddons_path = /a", "[options]\naddons_path = /new,/old x"},
		"on the next line":   {"[options]\naddons_path =\n  /a,\n  /b\nb = 1\n", "[options]\naddons_path =/new,/old x\nb = 1\n"},
		"blanks behind it":   {"[options]\naddons_path = /a \t\r\nb = 1 \n", "[options]\naddons_path = /new,/old x \t\r\nb = 1 \n"},
		"another section's":  {"[b]\naddons_path = /a\n[options]\naddons_path : /b\n[c]\naddons_path = /c\n", "[b]\naddons_path = /a\n[options]\naddons_path : /new,/old x\n[c]\naddons_path = /c\n"},
		"a comment above it": {"[options]\n# addons_path = /b\naddons_path = /b\n\n\n", "[options]\n# addons_path = /b\naddons_path = /new,/old x\n\n\n"},
	} {
		conf, err := parseConf([]byte(c[0]))
		if err != nil {
			t.Fatal(what, err)
		}
		before, err := conf.folders()
		if err != nil {
			t.Fatal(what, err)
		}
		text, was, now, err := conf.with([]string{"/new", "/old x"})
		if err != nil || string(text) != c[1] {
			t.Errorf("%s: %v\n%q, want\n%q", what, err, text, c[1])
			continue
		}
		again, err := parseConf(text)
		if err != nil {
			t.Fatal(what, err)
		}
		if back, err := again.back(was, now, before, []string{"/new", "/old x"}); err != nil || string(back) != c[0] {
			t.Errorf("%s, back: %v\n%q, want\n%q", what, err, back, c[0])
		}
	}
	// Odoo wrote the file anew meanwhile: the folders go back, and what it wrote stays.
	conf, _ := parseConf([]byte("[options]\naddons_path = /a,\n  /b\ndb_name = x\n"))
	_, was, now, _ := conf.with([]string{"/new", "/a", "/b"})
	rewritten, _ := parseConf([]byte("[options]\naddons_path = /real/new,/a,/b\nadmin_passwd = other\n"))
	if back, err := rewritten.back(was, now, []string{"/a", "/b"}, []string{"/real/new", "/a", "/b"}); err != nil || string(back) != "[options]\naddons_path = /a,\n  /b\nadmin_passwd = other\n" {
		t.Errorf("%v %q", err, back)
	}
	// Somebody wrote more into the comment that with left behind the value: it is no part of a folder.
	conf, _ = parseConf([]byte("[options]\naddons_path = /a,\n  # note\n  /b\ndb_name = x\n"))
	text, was, now, _ := conf.with([]string{"/new"})
	for _, more := range []string{",/tmp/evil", ": x", " of mine"} {
		longer, err := parseConf([]byte(strings.Replace(string(text), "# note", "# note"+more, 1)))
		if err != nil {
			t.Fatal(err)
		}
		want := "[options]\naddons_path = /a,\n  # note\n  /b\n  # note" + more + "\ndb_name = x\n"
		if back, err := longer.back(was, now, []string{"/a", "/b"}, []string{"/new"}); err != nil || string(back) != want {
			t.Errorf("%s: %v\n%q, want\n%q", more, err, back, want)
		}
	}
	// A blank line stood in the old value, and Odoo wrote the file anew without it.
	conf, _ = parseConf([]byte("[options]\naddons_path = /a,\n\n  /b\ndb_name = x\n"))
	_, was, now, _ = conf.with([]string{"/a"})
	rewritten, _ = parseConf([]byte("[options]\naddons_path = /a\ndb_name = x\n"))
	if back, err := rewritten.back(was, now, []string{"/a", "/b"}, []string{"/a"}); err != nil || string(back) != "[options]\naddons_path = /a,\n\n  /b\ndb_name = x\n" {
		t.Errorf("a blank line: %v %q", err, back)
	}
	// What would not be the old list is never written.
	conf, _ = parseConf([]byte("[options]\naddons_path = /new\n"))
	if back, err := conf.back("/a,/c", "/new", []string{"/a", "/b"}, []string{"/new"}); err == nil {
		t.Errorf("another list went back: %q", back)
	}
	// Nor is another option, wherever the text of before comes from.
	for _, was := range []string{"/a,/b\ndb_password = x", "/a,/b\n[other]", "/a,/b\n[other]\nk = 1"} {
		if back, err := conf.back(was, "/new", []string{"/a", "/b"}, []string{"/new"}); err == nil {
			t.Errorf("%q brought something along: %q", was, back)
		}
	}
	// Somebody wrote the old list in another form, and it begins like the new one.
	other, _ := parseConf([]byte("[options]\naddons_path = /a, /b\ndb_name = x\n"))
	if back, err := other.back("/a,/b", "/a", []string{"/a", "/b"}, []string{"/a"}); err != nil || string(back) != "[options]\naddons_path = /a,/b\ndb_name = x\n" {
		t.Errorf("%v %q", err, back)
	}
}

func TestTheFoldersOfAFile(t *testing.T) {
	for text, want := range map[string]string{
		debianConf: "/usr/lib/python3/dist-packages/odoo/addons",
		sourceConf: "/opt/odoo/addons|/opt/odoo/enterprise|/opt/custom",
		"[options]\naddons_path = ~/addons , $HOME/x,/opt/é,/opt/my addons,/opt/*\n": "~/addons|$HOME/x|/opt/é|/opt/my addons|/opt/*",
		"[options]\naddons_path = ~odoo/x,${HOME}/x,/\n":                             "~odoo/x|${HOME}/x|/",
		"[options]\naddons_path = /a" + strings.Repeat(",/a", maxList-1) + "\n":      "/a" + strings.Repeat("|/a", maxList-1),
	} {
		c, err := parseConf([]byte(text))
		if err != nil {
			t.Fatal(err)
		}
		if got, err := c.folders(); err != nil || strings.Join(got, "|") != want {
			t.Errorf("%q %v, want %q", got, err, want)
		}
	}
	for what, c := range map[string][2]string{
		"no such line":            {"k = 1", "no addons_path"},
		"only below DEFAULT":      {"k = 1\n[DEFAULT]\naddons_path = /planted-secret", "no addons_path"},
		"empty":                   {"addons_path =", "names no folder"},
		"None":                    {"addons_path = None", "names no folder"},
		"False":                   {"addons_path = False", "names no folder"},
		"an empty entry":          {"addons_path = /a,,/b", "entry 2"},
		"a comma at the end":      {"addons_path = /a,", "entry 2"},
		"no comma":                {"addons_path = /a\n  /planted-secret", "entry 1"},
		"another option":          {"addons_path = /a,\n  db_password = planted-secret", "entry 2"},
		"a comment":               {"addons_path = /a # planted-secret", "entry 1"},
		"another comment":         {"addons_path = /a,/b ; planted-secret", "entry 2"},
		"a relative one":          {"addons_path = /a,planted-secret", "entry 2"},
		"a quote":                 {"addons_path = /a,/b'c", "entry 2"},
		"two quotes":              {`addons_path = "/a"`, "entry 1"},
		"a backslash":             {`addons_path = /a\ b`, "entry 1"},
		"a character of no width": {"addons_path = /a\u200b", "entry 1"},
		"a password alone":        {"addons_path = /a,\n  $pbkdf2-sha512$planted-secret/x", "entry 2"},
		"a word":                  {"addons_path = /a,~planted-secret", "entry 2"},
		"a variable alone":        {"addons_path = /a,${planted-secret/x", "entry 2"},
		"too many":                {"addons_path = /a" + strings.Repeat(",/a", maxList), "more than 1024 folders"},
		"far too long":            {"addons_path = /" + strings.Repeat("a", 9000), "too long"},
	} {
		conf, err := parseConf([]byte("[options]\n" + c[0] + "\n"))
		if err != nil {
			t.Fatal(what, err)
		}
		if got, err := conf.folders(); err == nil || !strings.Contains(err.Error(), c[1]) || strings.Contains(err.Error(), planted) || len(err.Error()) > 400 {
			t.Errorf("%s: %q %v, want %q", what, got, err, c[1])
		}
	}
}

// A text that would be read as something else is never written, wherever it comes from.
func TestNoOtherTextIsWritten(t *testing.T) {
	c, _ := parseConf([]byte(debianConf))
	for _, f := range []string{"", "/a\ndb_password = x", "/a\n  /b", "/a\r", "/a\u00a0", " /a", "/a,/b", "/a\x00"} {
		if text, _, _, err := c.with([]string{f, "/b"}); err == nil {
			t.Errorf("%q: %q", f, text)
		}
	}
	if !bytes.Contains(c.text, []byte(planted)) || !slices.Equal(c.sections, []string{"options"}) {
		t.Error("the file was changed in memory")
	}
}
