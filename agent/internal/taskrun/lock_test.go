package taskrun

import (
	"bufio"
	"context"
	"errors"
	"os"
	"os/exec"
	"sync"
	"testing"
	"time"
)

func TestLockSerialisesInProcessAndTimesOut(t *testing.T) {
	l, err := NewLocks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	unlock, err := l.Lock(t.Context(), "host:1", time.Second)
	if err != nil {
		t.Fatal(err)
	}
	began := time.Now()
	if _, err := l.Lock(t.Context(), "host:1", 150*time.Millisecond); !errors.Is(err, ErrLockTimeout) {
		t.Fatalf("want ErrLockTimeout, got %v", err)
	}
	if time.Since(began) < 140*time.Millisecond {
		t.Fatal("gave up too early")
	}
	other, err := l.Lock(t.Context(), "host:2", time.Second) // another resource is free
	if err != nil {
		t.Fatal(err)
	}
	other()
	unlock()
	again, err := l.Lock(t.Context(), "host:1", time.Second)
	if err != nil {
		t.Fatalf("released lock must be free: %v", err)
	}
	again()
}

func TestLockExcludesTwoHoldersAtOnce(t *testing.T) {
	l, _ := NewLocks(t.TempDir())
	var mu sync.Mutex
	inside, worst := 0, 0
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			unlock, err := l.Lock(context.Background(), "host:1", 10*time.Second)
			if err != nil {
				t.Error(err)
				return
			}
			mu.Lock()
			inside++
			worst = max(worst, inside)
			mu.Unlock()
			time.Sleep(5 * time.Millisecond)
			mu.Lock()
			inside--
			mu.Unlock()
			unlock()
		}()
	}
	wg.Wait()
	if worst != 1 {
		t.Fatalf("%d holders at once", worst)
	}
}

func TestLockContextCancelStopsTheWait(t *testing.T) {
	l, _ := NewLocks(t.TempDir())
	unlock, _ := l.Lock(t.Context(), "host:1", time.Second)
	defer unlock()
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := l.Lock(ctx, "host:1", time.Minute); !errors.Is(err, context.Canceled) {
		t.Fatalf("got %v", err)
	}
}

// A second agent process cannot run the same resource: flock in the state directory, tested with a
// real second process (this test binary, re-executed) that is then killed with SIGKILL.
func TestHelperHoldLock(t *testing.T) {
	dir := os.Getenv("LOCK_HELPER_DIR")
	if dir == "" {
		t.Skip("helper process")
	}
	l, _ := NewLocks(dir)
	if _, err := l.Lock(context.Background(), os.Getenv("LOCK_HELPER_RESOURCE"), 5*time.Second); err != nil {
		os.Stdout.WriteString("failed: " + err.Error() + "\n")
		os.Exit(1)
	}
	os.Stdout.WriteString("locked\n")
	select {} // hold it until killed
}

func TestASecondProcessCannotTakeTheSameResourceAndAKilledHolderReleasesIt(t *testing.T) {
	dir := t.TempDir()
	cmd := exec.Command(os.Args[0], "-test.run=^TestHelperHoldLock$")
	cmd.Env = append(os.Environ(), "LOCK_HELPER_DIR="+dir, "LOCK_HELPER_RESOURCE=host:1")
	out, _ := cmd.StdoutPipe()
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer cmd.Process.Kill()
	line, _ := bufio.NewReader(out).ReadString('\n')
	if line != "locked\n" {
		t.Fatalf("helper said %q", line)
	}
	l, _ := NewLocks(dir)
	if _, err := l.Lock(t.Context(), "host:1", 200*time.Millisecond); !errors.Is(err, ErrLockTimeout) {
		t.Fatalf("another process holds host:1, want ErrLockTimeout, got %v", err)
	}
	free, err := l.Lock(t.Context(), "host:2", time.Second)
	if err != nil {
		t.Fatalf("other resources are free: %v", err)
	}
	free()
	cmd.Process.Kill() // kill -9: the kernel drops the flock
	cmd.Wait()
	unlock, err := l.Lock(t.Context(), "host:1", 2*time.Second)
	if err != nil {
		t.Fatalf("a dead holder must not leave the lock behind: %v", err)
	}
	unlock()
}
