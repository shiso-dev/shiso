package agentcmd

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/state"
)

const rotatePath = "/agent/v1/keys/rotate"

func (b *box) previousPath() string { return b.cfg.KeyPath + ".previous" }

// do changes the stub under its lock.
func (s *stub) do(change func()) {
	s.mu.Lock()
	defer s.mu.Unlock()
	change()
}

// accepted counts the requests to path that carried an accepted signature.
func (s *stub) accepted(path string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	n := 0
	for i, p := range s.paths {
		if p == path && s.verdicts[i] == "" {
			n++
		}
	}
	return n
}

// start runs the agent; stop ends it and returns what Run returned.
func (b *box) start() (stop func() error) {
	b.t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	return func() error {
		cancel()
		return <-done
	}
}

// online waits until the agent asks for work again with a key the platform accepts.
func (b *box) online() {
	b.t.Helper()
	before := b.stub.accepted("/agent/v1/tasks/next")
	waitFor(b.t, func() bool { return b.stub.accepted("/agent/v1/tasks/next") >= before+3 })
}

// settled: the file and the platform hold the same key and no renewal is open.
func (b *box) settled() bool {
	k, err := state.LoadKey(b.cfg.KeyPath)
	_, pending := os.Stat(pendingPath(b.cfg))
	return err == nil && os.IsNotExist(pending) && b.stub.platformKey() == state.PublicKey(k)
}

func (b *box) age(days int) {
	b.t.Helper()
	at := time.Now().Add(-time.Duration(days) * 24 * time.Hour)
	if err := os.Chtimes(b.cfg.KeyPath, at, at); err != nil {
		b.t.Fatal(err)
	}
}

func read(t *testing.T, path string) string {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(raw)
}

func TestTheNewKeyIsOnDiskBeforeItIsSent(t *testing.T) {
	b := newBox(t)
	b.enroll()
	var mode os.FileMode
	var saved string
	b.stub.onRotate = func() {
		if fi, err := os.Stat(pendingPath(b.cfg)); err == nil {
			mode = fi.Mode().Perm()
		}
		if k, err := state.LoadKey(pendingPath(b.cfg)); err == nil {
			saved = state.PublicKey(k)
		}
	}
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	if mode != 0o600 || saved == "" || saved != b.stub.rotations[0]["new_public_key"] {
		t.Fatalf("when the request arrived the file had mode %v and key %q", mode, saved)
	}
}

func TestAStopAtAnyPointOfARenewalIsRecoveredWithoutAPerson(t *testing.T) {
	for _, point := range []string{"key-saved", "key-sent", "key-confirmed", "key-previous-removed", "key-linked", "key-renamed"} {
		t.Run(point, func(t *testing.T) {
			b := newBox(t)
			b.enroll()
			if err := RotateKey(context.Background(), b.env, b.cfg); err != nil { // so a previous key exists
				t.Fatal(err)
			}
			stopped := errors.New("stopped")
			b.env.Hook = func(p string) error {
				if p == point {
					return stopped
				}
				return nil
			}
			if err := RotateKey(context.Background(), b.env, b.cfg); !errors.Is(err, stopped) {
				t.Fatalf("the renewal never came to this point: %v", err)
			}
			if _, err := state.LoadKey(b.cfg.KeyPath); err != nil {
				t.Fatalf("agent.key must exist at every moment: %v", err)
			}
			b.env.Hook, b.env.Clock = nil, &fastClock{}
			stop := b.start()
			b.online()
			waitFor(t, b.settled)
			if err := stop(); err != nil {
				t.Fatal(err)
			}
		})
	}
}

// A proxy may send one request twice: the second is refused, and the first has taken effect.
func TestARefusedSignatureNeverDeletesTheNewKey(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.stub.rotateStatus, b.stub.rotateCode, b.stub.rotateApply = 401, "invalid_signature", true
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	if !b.settled() {
		t.Fatal("the key the platform holds must be the agent's key")
	}
}

func TestAnAnswerThatIsNotThePlatformsNeverDeletesTheNewKey(t *testing.T) {
	for _, status := range []int{400, 403, 404, 413} {
		b := newBox(t)
		b.enroll()
		b.stub.rotateStatus, b.stub.rotateApply, b.stub.bare = status, true, true
		if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
			t.Fatal("expected an error")
		}
		pending, err := state.LoadKey(pendingPath(b.cfg))
		if err != nil || state.PublicKey(pending) != b.stub.platformKey() {
			t.Fatalf("status %d from a proxy: the only working key is gone (%v)", status, err)
		}
	}
}

// The service and the command share the files: whatever the order, file and platform agree.
func TestTwoRenewalsAtOnceNeverLoseAKey(t *testing.T) {
	b := newBox(t)
	b.enroll()
	stop := b.start()
	for i := range 25 {
		var wg sync.WaitGroup
		errs := make([]error, 2)
		for n := range errs {
			wg.Go(func() { errs[n] = RotateKey(context.Background(), b.env, b.cfg) })
		}
		wg.Wait()
		if err := errors.Join(errs...); err != nil || !b.settled() {
			t.Fatalf("round %d: %v", i, err)
		}
	}
	b.online()
	if err := stop(); err != nil {
		t.Fatal(err)
	}
}

func TestARevokedAgentStopsAlsoWhenTheAnswerToItsRenewalWasLost(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.stub.rotateStatus, b.stub.rotateApply = 503, true
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Fatal("expected an error")
	}
	b.stub.do(func() { b.stub.st.Revoked[agentID] = true })
	if err := b.runToTheEnd(t); Code(err) != ExitRevoked {
		t.Fatalf("got %v (code %d)", err, Code(err))
	}
}

func TestARevokedAgentWhosePreviousKeyIsKnownStopsWithoutRenewing(t *testing.T) {
	b := newBox(t)
	b.enroll()
	first := b.stub.platformKey()
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	b.stub.do(func() { b.stub.st.Keys[agentID], b.stub.st.Revoked[agentID] = first, true })
	sent := b.stub.count(rotatePath)
	if err := b.runToTheEnd(t); Code(err) != ExitRevoked {
		t.Fatalf("got %v (code %d)", err, Code(err))
	}
	if b.stub.count(rotatePath) != sent {
		t.Fatal("a revoked agent asked for a new key")
	}
}

// runToTheEnd runs the agent until it ends by itself.
func (b *box) runToTheEnd(t *testing.T) error {
	t.Helper()
	b.env.Clock = &fastClock{}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	return Run(ctx, b.env, b.cfg)
}

func TestAPrivateKeyIsNeverSentOrLogged(t *testing.T) {
	b := newBox(t)
	b.enroll()
	secrets := []string{strings.TrimSpace(read(t, b.cfg.KeyPath))}
	b.stub.rotateStatus, b.stub.rotateApply = 503, true
	err := RotateKey(context.Background(), b.env, b.cfg)
	secrets = append(secrets, strings.TrimSpace(read(t, pendingPath(b.cfg))))
	b.stub.rotateStatus = 0
	if err2 := RotateKey(context.Background(), b.env, b.cfg); err2 != nil {
		t.Fatal(err2)
	}
	text := b.logs.String() + err.Error()
	for _, body := range b.stub.bodies {
		text += string(body)
	}
	for _, secret := range secrets {
		if strings.Contains(text, secret) {
			t.Fatal("a private key left the server")
		}
	}
}

func TestTheKeyIsRenewedAfterAYear(t *testing.T) {
	for days, want := range map[int]int{364: 0, 366: 1, 0: 0, -2: 1} { // -2: made while the clock ran ahead
		b := newBox(t)
		b.enroll()
		b.age(days)
		b.env.Clock = &fastClock{}
		stop := b.start()
		b.online()
		waitFor(t, b.settled)
		if err := stop(); err != nil {
			t.Fatal(err)
		}
		if n := b.stub.count(rotatePath); n != want {
			t.Errorf("a key of %d days: %d renewals, want %d", days, n, want)
		}
	}
}

// napClock notes a long wait: a lost answer must not cost the server a minute.
type napClock struct {
	fastClock
	long bool
}

func (c *napClock) Sleep(ctx context.Context, d time.Duration) error {
	if d >= time.Minute {
		c.mu.Lock()
		c.long = true
		c.mu.Unlock()
	}
	return c.fastClock.Sleep(ctx, d)
}

func TestARunningAgentGoesOnAtOnceAfterALostAnswer(t *testing.T) {
	b := newBox(t)
	b.enroll()
	clock := &napClock{}
	b.env.Clock = clock
	stop := b.start()
	b.online()
	command := b.env
	command.Clock = nil
	b.stub.do(func() { b.stub.rotateStatus, b.stub.rotateApply = 503, true })
	if err := RotateKey(context.Background(), command, b.cfg); err == nil {
		t.Fatal("expected an error")
	}
	b.online()
	if err := stop(); err != nil || !b.settled() {
		t.Fatalf("%v; settled: %v", err, b.settled())
	}
	if clock.long {
		t.Fatal("the agent waited a minute")
	}
}

// The platform has the new key, the running agent still signs with the old one, and the request
// that confirms the new key fails: agent.key is then the old key. The agent must find the new one
// by itself, or its refused heartbeat comes before every poll and it never asks for work again.
func TestARunningAgentGoesOnWhenTheConfirmationOfItsNewKeyFails(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.age(366)
	b.env.Clock = &fastClock{}
	failed := false
	b.stub.heartbeat = func() (int, string) { // reached only with an accepted signature
		if len(b.stub.rotations) > 0 && !failed {
			failed = true // the old key is refused by now, so this is the confirmation
			return 503, "internal_error"
		}
		return 200, ""
	}
	stop := b.start()
	waitFor(t, func() bool { return b.stub.count(rotatePath) >= 1 })
	b.online()
	if err := stop(); err != nil || !b.settled() {
		t.Fatalf("%v; settled: %v", err, b.settled())
	}
	b.stub.do(func() {
		if !failed {
			t.Error("the confirmation did not fail: the test did not force the order")
		}
	})
}

func TestAnUnfinishedRenewalOfAYoungKeyIsFinishedAtTheNextStart(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.stub.rotateStatus = 503 // it never took effect
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Fatal("expected an error")
	}
	b.stub.rotateStatus = 0
	b.env.Clock = &fastClock{}
	stop := b.start()
	waitFor(t, b.settled)
	b.online()
	if err := stop(); err != nil {
		t.Fatal(err)
	}
	if r := b.stub.rotations; len(r) != 2 || r[0]["new_public_key"] != r[1]["new_public_key"] {
		t.Fatalf("a key that was sent must be sent again, never another one: %v", r)
	}
}

// The first request waits in the platform's queue and takes effect after the agent gave up.
func TestARenewalThatTakesEffectLateDoesNotLoseTheKey(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.stub.rotateStatus = 503
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Fatal("expected an error")
	}
	late := b.stub.rotations[0]["new_public_key"]
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Fatal("expected an error")
	}
	b.stub.st.Keys[agentID], b.stub.rotateStatus = late, 0
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil || !b.settled() || b.stub.platformKey() != late {
		t.Fatalf("%v; settled: %v", err, b.settled())
	}
}

func TestAHalfWrittenNewKeyIsReplacedOnlyWhileTheKeyWorks(t *testing.T) {
	for _, text := range []string{"", "AAAA"} {
		b := newBox(t)
		b.enroll()
		if err := os.WriteFile(pendingPath(b.cfg), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		good := b.stub.platformKey()
		pub, _, _ := ed25519.GenerateKey(nil)
		b.stub.st.Keys[agentID] = base64.StdEncoding.EncodeToString(pub)
		if err := RotateKey(context.Background(), b.env, b.cfg); err == nil || read(t, pendingPath(b.cfg)) != text {
			t.Fatalf("with a refused key nothing may be deleted: %v", err)
		}
		b.stub.st.Keys[agentID] = good
		if err := RotateKey(context.Background(), b.env, b.cfg); err != nil || !b.settled() {
			t.Fatalf("%q: %v", text, err)
		}
	}
}

func TestAnAgentReconnectsToAPlatformRestoredFromABackup(t *testing.T) {
	for name, prepare := range map[string]func(*stub){
		"renews at once":           func(*stub) {},
		"the first answer is lost": func(s *stub) { s.rotateStatus, s.rotateApply = 503, true },
	} {
		t.Run(name, func(t *testing.T) {
			b := newBox(t)
			b.enroll()
			old := b.stub.platformKey()
			if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
				t.Fatal(err)
			}
			mine := state.PublicKey(b.key())
			b.stub.st.Keys[agentID] = old
			prepare(b.stub)
			b.env.Clock = &fastClock{}
			stop := b.start()
			b.online()
			if err := stop(); err != nil {
				t.Fatal(err)
			}
			if b.stub.platformKey() != mine || state.PublicKey(b.key()) != mine {
				t.Fatal("the platform must hold the key of agent.key again")
			}
		})
	}
}

// Restored to an older version, which refuses the proof: the agent works on with the previous key.
func TestAnAgentReconnectsToAnOlderPlatformRestoredFromABackup(t *testing.T) {
	b := newBox(t)
	b.enroll()
	old := b.stub.platformKey()
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	mine, previous := read(t, b.cfg.KeyPath), read(t, b.previousPath())
	b.stub.st.Keys[agentID], b.stub.noProof = old, true
	b.env.Clock = &fastClock{}
	stop := b.start()
	b.online()
	if err := stop(); err != nil {
		t.Fatal(err)
	}
	if read(t, b.cfg.KeyPath) != mine || read(t, b.previousPath()) != previous {
		t.Fatal("the key files must stay as they are")
	}
}

func TestAnUnknownKeyOnThePlatformChangesNoFileAndIsNotTriedAllTheTime(t *testing.T) {
	b := newBox(t)
	b.enroll()
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	b.stub.rotateStatus = 503
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Fatal("expected an error")
	}
	paths := []string{b.cfg.KeyPath, pendingPath(b.cfg), b.previousPath()}
	var before []string
	for _, p := range paths {
		before = append(before, read(t, p))
	}
	pub, _, _ := ed25519.GenerateKey(nil)
	b.stub.st.Keys[agentID] = base64.StdEncoding.EncodeToString(pub)
	b.env.Clock = &fastClock{}
	start := b.env.Clock.Now()
	sent := b.stub.count("/agent/v1/heartbeat")
	stop := b.start()
	waitFor(t, func() bool { return b.stub.count("/agent/v1/heartbeat") >= sent+40 })
	if err := stop(); err != nil {
		t.Fatal(err)
	}
	minutes := int(b.env.Clock.Now().Sub(start)/time.Minute) + 1
	if n := b.stub.count("/agent/v1/heartbeat") - sent; n > 4*minutes+6 { // its own (twice, for the clock) and one for each other key
		t.Errorf("%d requests in %d minutes", n, minutes)
	}
	for i, p := range paths {
		if read(t, p) != before[i] {
			t.Errorf("%s changed", filepath.Base(p))
		}
	}
	if !strings.Contains(b.logs.String(), "enrol this host again") {
		t.Error("the log must say what to do")
	}
}

func TestARefusedRenewalIsTriedAgainAtTheNextRoundOnly(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.age(366)
	b.stub.noProof = true // an older platform refuses the proof
	b.env.Clock = &fastClock{}
	stop := b.start()
	waitFor(t, func() bool { return b.stub.count(rotatePath) == 1 })
	b.online()
	if err := stop(); err != nil {
		t.Fatal(err)
	}
	if n := b.stub.count(rotatePath); n != 1 || b.stub.rotations[0]["proof"] == "" {
		t.Fatalf("%d requests, the first with proof %q", n, b.stub.rotations[0]["proof"])
	}
	if !b.settled() {
		t.Fatal("the key in use must stay and the refused one must go")
	}
}

func TestNoRenewalStartsDuringProbationButALostAnswerIsSettled(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.age(366)
	b.probation("0.1.0", "t")
	b.env.Clock = &fastClock{}
	stop := b.start()
	waitFor(t, func() bool { return b.stub.count("/agent/v1/heartbeat") >= 3 })
	if n := b.stub.count(rotatePath); n != 0 {
		t.Errorf("%d renewals during probation", n)
	}
	if err := stop(); err != nil {
		t.Fatal(err)
	}
	b.stub.rotateStatus, b.stub.rotateApply = 503, true
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Fatal("expected an error")
	}
	stop = b.start()
	waitFor(t, b.settled)
	if err := stop(); err != nil {
		t.Fatal(err)
	}
}

func TestATaskThatRunsDuringARenewalReportsOnceWithTheNewKey(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.stub.tasks = [][]byte{serveable(taskID, "m1", 700)}
	stop := b.start()
	waitFor(t, func() bool { return len(b.stub.posted()) == 2 })
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return len(b.stub.posted()) == 3 })
	polls := b.stub.count("/agent/v1/tasks/next") // a poll later the acknowledgement is back too
	waitFor(t, func() bool { return b.stub.count("/agent/v1/tasks/next") > polls })
	if err := stop(); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(b.stub.posted(), ","); got != taskID+"/accepted,"+taskID+"/started,"+taskID+"/succeeded" {
		t.Fatalf("reported %s", got)
	}
}

// A proxy can spoil one signed request. The platform takes the use of a replaced key for a leak, so
// the agent may not reach for it while its own key works.
func TestARequestSpoiltOnTheWayNeverBringsOutTheReplacedKey(t *testing.T) {
	b := newBox(t)
	b.enroll()
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	_, current, machineID, err := b.env.identity(b.cfg)
	if err != nil {
		t.Fatal(err)
	}
	k, err := newKeyring(b.env, b.cfg, agentID, machineID)
	if err != nil {
		t.Fatal(err)
	}
	if got := k.reload(context.Background(), current); !current.Equal(got) {
		t.Error("a working key must stay the agent's key")
	}
	b.stub.do(func() { b.stub.rotateStatus, b.stub.rotateCode = 401, "invalid_signature" })
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Error("a renewal that did not happen must not look like one")
	}
	b.stub.do(func() {
		for i, v := range b.stub.verdicts {
			if v != "" {
				t.Errorf("request %d (%s): %s", i, b.stub.paths[i], v)
			}
		}
	})
	if strings.Contains(b.logs.String(), "enrol this host again") {
		t.Error("nothing is wrong with this host")
	}
}

// As root it would leave an agent.key that the service cannot read.
func TestOnlyTheOwnerOfTheKeyMayRenewIt(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root owns the file of this test")
	}
	b := newBox(t)
	b.enroll()
	b.cfg.KeyPath = "/etc/passwd"
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil || !strings.Contains(err.Error(), "sudo -u shiso-agent") {
		t.Errorf("got %v", err)
	}
}

func TestLogReadingGoesOnAfterARenewal(t *testing.T) {
	const logsPath = "/agent/v1/logs/next"
	b := newBox(t)
	b.enroll()
	stop := b.start()
	waitFor(t, func() bool { return b.stub.accepted(logsPath) >= 1 })
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	before := b.stub.accepted(logsPath)
	waitFor(t, func() bool { return b.stub.accepted(logsPath) > before })
	if err := stop(); err != nil {
		t.Fatal(err)
	}
}

// The guide's steps after a suspected leak.
func TestEnrollingWithoutTheKeyFilesMakesANewKey(t *testing.T) {
	b := newBox(t)
	b.enroll()
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	leaked := []string{b.stub.platformKey(), read(t, b.previousPath())}
	for _, p := range []string{b.cfg.KeyPath, b.previousPath()} {
		if err := os.Remove(p); err != nil {
			t.Fatal(err)
		}
	}
	b.stub.tokenUsed = false
	b.enroll()
	if now := b.stub.platformKey(); now == leaked[0] || read(t, b.cfg.KeyPath) == leaked[1] || !b.settled() {
		t.Fatal("the leaked key is still in use")
	}
}
