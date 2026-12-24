package secrets

import (
	"context"
	"errors"
	"io"
	"net"
	"os"
	"os/user"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

const planted = "planted-7f3c0b1e-value"

var values = map[string]string{"password": planted, "key": "line one\nline two"}

// folder has a short path: a socket's name has a limit of 107 bytes.
func folder(t *testing.T) string {
	t.Helper()
	dir, err := os.MkdirTemp("", "s")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(dir) })
	return dir
}

func me(t *testing.T) string {
	t.Helper()
	u, err := user.Current()
	if err != nil {
		t.Fatal(err)
	}
	return u.Username
}

// other is the name of a user of this machine who is not the one that runs the tests.
func other(t *testing.T) string {
	t.Helper()
	if os.Getuid() == 0 {
		return "nobody"
	}
	return "root"
}

func within(t *testing.T, d time.Duration) {
	t.Helper()
	old := limit
	limit = d
	t.Cleanup(func() { limit = old })
}

func gone(t *testing.T, dir string) {
	t.Helper()
	if left, _ := os.ReadDir(dir); len(left) != 0 {
		t.Fatalf("left in the request folder: %v", left)
	}
}

func TestTheJobGetsTheValuesOnceAndNothingStays(t *testing.T) {
	dir := folder(t)
	got := make(chan map[string]string, 1)
	err := Give(t.Context(), dir, me(t), values, func(context.Context) error {
		info, err := os.Lstat(filepath.Join(dir, Name)) // the socket is there before the job starts
		if err != nil || info.Mode().Type() != os.ModeSocket {
			t.Errorf("before the start: %v %v", info, err)
		}
		go func() {
			v, err := Take(dir, me(t), "password", "key")
			if err != nil {
				t.Error(err)
			}
			got <- v
		}()
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if v := <-got; len(v) != 2 || v["password"] != planted || v["key"] != values["key"] {
		t.Fatalf("got %d values", len(v))
	}
	gone(t, dir)
	if v, err := Take(dir, me(t), "password", "key"); err == nil || v != nil {
		t.Fatal("a second answer")
	}
}

func TestAnotherUserWhoConnectsGetsNothing(t *testing.T) {
	within(t, 300*time.Millisecond)
	dir := folder(t)
	read := make(chan string, 1)
	err := Give(t.Context(), dir, other(t), values, func(context.Context) error { // the job's user is somebody else
		c, err := net.Dial("unix", filepath.Join(dir, Name))
		if err != nil {
			t.Error(err)
			read <- ""
			return err
		}
		go func() { b, _ := io.ReadAll(c); read <- string(b) }()
		return nil
	})
	if err == nil {
		t.Fatal("given to the wrong user")
	}
	if b := <-read; b != "" {
		t.Fatalf("the wrong user read %d bytes", len(b))
	}
	gone(t, dir)
}

func TestAJobWhoseSocketAnotherUserAnswersStops(t *testing.T) {
	dir := folder(t)
	err := Give(t.Context(), dir, me(t), values, func(context.Context) error {
		if v, err := Take(dir, other(t), "password", "key"); err == nil || v != nil {
			t.Error("the job took values from another user than the agent's")
		} else if strings.Contains(err.Error(), planted) {
			t.Error("the error shows the value")
		}
		return errors.New("stop here")
	})
	if err == nil || err.Error() != "stop here" {
		t.Fatal(err)
	}
	gone(t, dir)
}

// What the agent's user could put where the socket should be. None of it is read, and none of it waits.
func TestTheJobTakesASocketOnly(t *testing.T) {
	secret := filepath.Join(folder(t), "shadow")
	if err := os.WriteFile(secret, []byte(`{"password":"`+planted+`"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, put := range map[string]func(path string) error{
		"nothing":       func(string) error { return nil },
		"a link":        func(p string) error { return os.Symlink(secret, p) },
		"a pipe":        func(p string) error { return syscall.Mkfifo(p, 0o666) },
		"a file":        func(p string) error { return os.Link(secret, p) },
		"a folder":      func(p string) error { return os.Mkdir(p, 0o777) },
		"a left socket": leftSocket,
		"a socket's link": func(p string) error {
			real := filepath.Join(filepath.Dir(secret), "real")
			ln, err := net.Listen("unix", real)
			if err != nil {
				return err
			}
			t.Cleanup(func() { ln.Close() })
			return os.Symlink(real, p)
		},
	} {
		t.Run(name, func(t *testing.T) {
			dir := folder(t)
			if err := put(filepath.Join(dir, Name)); err != nil {
				t.Fatal(err)
			}
			began := time.Now()
			v, err := Take(dir, me(t), "password", "key")
			if err == nil || v != nil {
				t.Fatal("the job took something")
			}
			if time.Since(began) > 5*time.Second {
				t.Fatal("the job waited for it")
			}
			if strings.Contains(err.Error(), planted) || strings.Contains(err.Error(), secret) {
				t.Fatalf("the error shows what it found: %v", err)
			}
		})
	}
}

// leftSocket is what an agent that was killed leaves behind: a socket nobody listens on.
func leftSocket(path string) error {
	ln, err := net.Listen("unix", path)
	if err != nil {
		return err
	}
	ln.(*net.UnixListener).SetUnlinkOnClose(false)
	return ln.Close()
}

func TestANewStartTakesThePlaceOfALeftSocket(t *testing.T) {
	dir := folder(t)
	if err := leftSocket(filepath.Join(dir, Name)); err != nil {
		t.Fatal(err)
	}
	taken := make(chan error, 1)
	err := Give(t.Context(), dir, me(t), values, func(context.Context) error {
		// The job may ask before systemd says that it runs: start does not wait for Give, nor Give for start.
		_, err := Take(dir, me(t), "password", "key")
		taken <- err
		return nil
	})
	if err := errors.Join(err, <-taken); err != nil {
		t.Fatal(err)
	}
	gone(t, dir)
}

func TestAStartThatFailsOrNeverAsksEndsWithoutTheSocket(t *testing.T) {
	within(t, 200*time.Millisecond)
	dir := folder(t)
	if err := Give(t.Context(), dir, me(t), values, func(context.Context) error { return errors.New("no unit") }); err == nil || err.Error() != "no unit" {
		t.Fatal(err)
	}
	gone(t, dir)
	err := Give(t.Context(), dir, me(t), values, func(context.Context) error { return nil })
	if err == nil || strings.Contains(err.Error(), planted) {
		t.Fatal(err)
	}
	gone(t, dir)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	limit = time.Minute
	if err := Give(ctx, dir, me(t), values, func(context.Context) error { return nil }); err == nil {
		t.Fatal("it went on after the task had ended")
	}
	gone(t, dir)
}

// A job that hears nothing more stops by itself.
func TestTheJobDoesNotWaitForEverForAnAnswer(t *testing.T) {
	within(t, 200*time.Millisecond)
	dir := folder(t)
	ln, err := net.Listen("unix", filepath.Join(dir, Name))
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	if v, err := Take(dir, me(t), "password", "key"); err == nil || v != nil {
		t.Fatal("values from an agent that says nothing")
	}
}

func TestAnAnswerThatIsCutOrTooLongIsNone(t *testing.T) {
	for name, text := range map[string]string{
		"cut":      `{"password":"` + planted,
		"too long": `{"password":"` + strings.Repeat("x", maxAnswer) + `"}`,
		"empty":    "",
		"no value": "{}",
	} {
		dir := folder(t)
		ln, err := net.Listen("unix", filepath.Join(dir, Name))
		if err != nil {
			t.Fatal(err)
		}
		go func() {
			if c, err := ln.Accept(); err == nil {
				io.WriteString(c, text)
				c.Close()
			}
		}()
		v, err := Take(dir, me(t), "password", "key")
		if err == nil || v != nil {
			t.Errorf("%s: the job took it", name)
		} else if strings.Contains(err.Error(), planted) {
			t.Errorf("%s: the error shows the value", name)
		}
		ln.Close()
	}
}

// The names an answer may have are the job's to say: as environment, one more name could run a command.
func TestAnAnswerWithAnotherNameIsRefusedWhole(t *testing.T) {
	for name, asked := range map[string][]string{
		"one too many": {"password"},
		"one missing":  {"password", "key", "user"},
		"another":      {"password", "RESTIC_PASSWORD_COMMAND"},
		"none asked":   nil,
	} {
		dir := folder(t)
		taken := make(chan error, 1)
		err := Give(t.Context(), dir, me(t), values, func(context.Context) error {
			v, err := Take(dir, me(t), asked...)
			if v != nil {
				t.Errorf("%s: the job took %d values", name, len(v))
			}
			taken <- err
			return nil
		})
		if err != nil {
			t.Fatal(err)
		}
		if err := <-taken; err == nil || strings.Contains(err.Error(), planted) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// A job that connects and reads nothing does not hold the agent when the task ends.
func TestAJobThatDoesNotReadEndsWithTheTask(t *testing.T) {
	dir := folder(t)
	ctx, cancel := context.WithCancel(t.Context())
	began := time.Now()
	big := map[string]string{"password": strings.Repeat("x", maxAnswer)} // more than the kernel keeps
	err := Give(ctx, dir, me(t), big, func(context.Context) error {
		c, err := net.Dial("unix", filepath.Join(dir, Name))
		if err != nil {
			return err
		}
		t.Cleanup(func() { c.Close() })
		time.AfterFunc(200*time.Millisecond, cancel)
		return nil
	})
	if err == nil || time.Since(began) > 10*time.Second {
		t.Fatalf("%v after %s", err, time.Since(began))
	}
	gone(t, dir)
}
