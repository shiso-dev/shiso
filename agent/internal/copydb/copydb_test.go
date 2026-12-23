package copydb

import (
	"bufio"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func code(err error) string {
	var e *Error
	if errors.As(err, &e) {
		return e.Code
	}
	if err != nil {
		return "untyped: " + err.Error()
	}
	return ""
}

func write(t *testing.T, path, data string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(data), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestDumpRowsAreStreamed(t *testing.T) {
	big := strings.Repeat("ab", 3<<20)
	dump := "--\nSET x;\n\nCOPY public.ir_attachment (id, name, db_datas, \"store_fname\", file_size, checksum) FROM stdin;\n" +
		"1\ta\\tb\\n\t" + big + "\taa/x\t3\tcc\n" +
		"2\t\\N\t\\N\t\\N\t\\N\t\\N\n" +
		"\\.\n\nother text\n"
	var got [][]string
	err := DumpRows(bufio.NewReaderSize(strings.NewReader(dump), 4096), []string{"id", "store_fname", "file_size", "checksum"}, func(f []string) error {
		got = append(got, append([]string{}, f...))
		return nil
	})
	want := [][]string{{"1", "aa/x", "3", "cc"}, {"2", Null, Null, Null}}
	if err != nil || len(got) != 2 || strings.Join(got[0], "|") != strings.Join(want[0], "|") || strings.Join(got[1], "|") != strings.Join(want[1], "|") {
		t.Fatalf("%v %v", got, err)
	}
	for name, bad := range map[string]string{
		"cut off":        strings.TrimSuffix(dump, "\\.\n\nother text\n"),
		"no table":       "nothing\n",
		"missing column": "COPY public.ir_attachment (id) FROM stdin;\n\\.\n",
	} {
		if err := DumpRows(bufio.NewReader(strings.NewReader(bad)), []string{"id", "store_fname"}, func([]string) error { return nil }); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestCompareAcceptsOnlyTheListedGaps(t *testing.T) {
	fresh := func() (*Manifest, []Problem, [][]string) {
		m := &Manifest{Files: []File{
			{Name: "aa/1", Size: 3, SHA1: "s1", Attachments: []int64{1, 2}},
			{Name: "bb/2", Size: 4, SHA1: "actual", Attachments: []int64{3}},
		}}
		m.Attachments.Rows = 5
		return m, []Problem{{Name: "bb/2", Problem: "wrong_hash", Attachments: []int64{3}}, {Name: "cc/3", Problem: "missing", Attachments: []int64{4}}}, [][]string{
			{"1", "aa/1", "3", "s1"}, {"2", "aa/1", Null, Null}, {"3", "bb/2", "9", "s2"}, {"4", "cc/3", "1", "s3"}, {"5", Null, Null, Null}}
	}
	run := func(m *Manifest, p []Problem, rows [][]string) error {
		return CompareRows(m, p, func(fn func([]string) error) error {
			for _, r := range rows {
				if err := fn(r); err != nil {
					return err
				}
			}
			return nil
		})
	}
	if err := run(fresh()); err != nil {
		t.Fatal(err)
	}
	for name, change := range map[string]func(*Manifest, *[]Problem, *[][]string){
		"row gone":          func(_ *Manifest, _ *[]Problem, r *[][]string) { *r = (*r)[1:] },
		"other row instead": func(_ *Manifest, _ *[]Problem, r *[][]string) { (*r)[0][0] = "9" },
		"same row twice":    func(_ *Manifest, _ *[]Problem, r *[][]string) { (*r)[1][0] = "1" },
		"other file":        func(_ *Manifest, _ *[]Problem, r *[][]string) { (*r)[0][1] = "bb/2" },
		"other size":        func(_ *Manifest, _ *[]Problem, r *[][]string) { (*r)[0][2] = "7" },
		"other hash":        func(_ *Manifest, _ *[]Problem, r *[][]string) { (*r)[0][3] = "zz" },
		"gap not listed":    func(_ *Manifest, p *[]Problem, _ *[][]string) { *p = (*p)[:1] },
		"count":             func(m *Manifest, _ *[]Problem, _ *[][]string) { m.Attachments.Rows = 6 },
	} {
		m, p, r := fresh()
		change(m, &p, &r)
		if code(run(m, p, r)) != "check_failed" {
			t.Errorf("%s: accepted", name)
		}
	}
}

// The error a caller may print carries the code and nothing from the server or the files.
func TestErrorTextIsOnlyTheCode(t *testing.T) {
	e := &Error{Code: "dump_failed", Detail: "password=x", Files: []Problem{{Name: "aa/secret"}}}
	if e.Error() != "dump_failed" {
		t.Error(e.Error())
	}
}

func TestMissingClientIsNamed(t *testing.T) {
	dir := t.TempDir()
	write(t, filepath.Join(dir, "15", "bin", "pg_dump"), "")
	pattern := []string{filepath.Join(dir, "*", "bin")}
	if got, err := ClientDir(pattern, 15); err != nil || got != filepath.Join(dir, "15", "bin") {
		t.Errorf("%s %v", got, err)
	}
	if _, err := ClientDir(pattern, 16); code(err) != "pg_dump_version_missing" {
		t.Error(err)
	}
}
