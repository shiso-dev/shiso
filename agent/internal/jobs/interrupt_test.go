package jobs

import (
	"context"
	"io"
	"os"
	"os/signal"
	"syscall"
	"testing"
	"time"
)

// reads is what stands on a terminal at which the administrator presses Ctrl-C and types nothing.
type reads struct{ pressed chan struct{} }

func (r reads) Read([]byte) (int, error) {
	_ = syscall.Kill(os.Getpid(), syscall.SIGINT)
	<-r.pressed
	return 0, io.EOF
}

// The program catches Ctrl-C itself (cmd/shiso-agent), so the question has to hear it: the answer is no.
func TestCtrlCAtTheQuestionIsNo(t *testing.T) {
	_, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	in := reads{make(chan struct{})}
	defer close(in.pressed)
	answer := make(chan error, 1)
	go func() { answer <- confirmed(in, io.Discard) }()
	select {
	case err := <-answer:
		if err == nil {
			t.Error("Ctrl-C counted as yes")
		}
	case <-time.After(5 * time.Second):
		t.Error("the question still waits after Ctrl-C")
	}
}
