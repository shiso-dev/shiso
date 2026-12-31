package transfer

import (
	"encoding/json"
	"net/http"
	"os"
	"strings"
	"testing"
	"time"
)

func TestASignatureIsTheOneSHISOMakes(t *testing.T) {
	var cases []struct {
		Name, Method, Host, Path, Region, Asked, Authorization string
		Query                                                  map[string]string
	}
	text, err := os.ReadFile("testdata/signing.json")
	if err != nil || json.Unmarshal(text, &cases) != nil || len(cases) < 3 {
		t.Fatal("no cases", err)
	}
	now := time.Date(2026, 12, 30, 12, 34, 56, 0, time.UTC)
	for _, c := range cases {
		asked, every := signed(c.Method, c.Host, c.Path, c.Query, nil, nil, c.Region, "AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", now)
		if asked != c.Asked || every.Get("Authorization") != c.Authorization {
			t.Errorf("%s: %q %q", c.Name, asked, every.Get("Authorization"))
		}
	}
}

// Amazon's own example of a request with a body ("PUT Object" in the S3 guide to Signature Version 4).
func TestARequestWithABodyIsSignedAsAmazonShows(t *testing.T) {
	_, every := signed("PUT", "examplebucket.s3.amazonaws.com", "/test%24file.text", nil,
		map[string]string{"date": "Fri, 24 May 2013 00:00:00 GMT", "x-amz-storage-class": "REDUCED_REDUNDANCY"}, []byte("Welcome to Amazon S3."),
		"us-east-1", "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", time.Date(2013, 5, 24, 0, 0, 0, 0, time.UTC))
	if got := every.Get("Authorization"); !strings.HasSuffix(got, "Signature=98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd") {
		t.Fatal(got)
	}
}

func TestThePathThatIsSentIsThePathThatIsSigned(t *testing.T) {
	r := newRig(t)
	r.place["folder"] = "my backups/a+b/über"
	r.wants("tested", "", "")
	if !strings.HasPrefix(r.store.asked[0], "PUT /backups/my%20backups/a%2Bb/%C3%BCber/shiso-test-") {
		t.Fatal(r.store.asked)
	}
}

func TestAFileIsWrittenReadComparedAndRemoved(t *testing.T) {
	for _, versioned := range []bool{false, true} {
		r := newRig(t)
		r.store.versioned = versioned
		r.wants("tested", "", "")
		if len(r.store.objects) != 0 {
			t.Fatal("left behind", r.store.objects)
		}
		if versioned && !strings.Contains(strings.Join(r.store.asked, "\n"), "DELETE /backups/odoo/"+strings.Split(strings.Split(r.store.asked[0], "/odoo/")[1], "?")[0]+"?versionId=v1") {
			t.Fatal("the version was not deleted", r.store.asked)
		}
	}
}

func TestALockedFileStaysAndTheAnswerSaysSo(t *testing.T) {
	r := newRig(t)
	r.store.versioned, r.store.locked = true, true
	if l := r.run(); l.Event != "tested" || l.Until != "2027-05-04" {
		t.Fatalf("%+v", l)
	}
	if len(r.store.objects) != 1 {
		t.Fatal(r.store.objects)
	}
}

func TestAStorageThatDoesNotRemoveFails(t *testing.T) {
	r := newRig(t)
	r.store.forgets = true
	r.wants("failed", "not_removed", "")
}

func TestOtherContentFailsAndTheFileIsRemoved(t *testing.T) {
	r := newRig(t)
	r.store.answer = func(w http.ResponseWriter, q *http.Request) bool {
		if q.Method != "GET" {
			return false
		}
		w.Write([]byte("something else"))
		return true
	}
	r.wants("failed", "other_content", "")
	if len(r.store.objects) != 0 {
		t.Fatal("left behind")
	}
}

func TestResticThatCannotReachTheStorageFails(t *testing.T) {
	for _, code := range []int{0, 1, 12} {
		r := newRig(t)
		r.setRestic(code)
		r.wants("failed", "restic_failed", "")
	}
	r := newRig(t)
	r.job.Restic += ".missing"
	r.wants("failed", "restic_missing", "")
}

func TestOnlyTheJobsOwnLinesAreRead(t *testing.T) {
	good := Line{V: 1, Event: "failed", Error: "storage", Code: "http_503"}
	if l, ok := ParseLine(good.text()); !ok || l != good {
		t.Fatal(good.text())
	}
	for _, text := range []string{
		`{"v":1,"event":"failed","error":"anything"}`, `{"v":1,"event":"failed","error":"storage","code":"AKIA"}`,
		`{"v":1,"event":"tested","until":"soon"}`, `{"v":1,"event":"tested","more":1}`, `{"v":2,"event":"tested"}`, `text`,
	} {
		if _, ok := ParseLine(text); ok {
			t.Error(text)
		}
	}
}
