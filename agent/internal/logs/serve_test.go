package logs

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"testing"
	"time"
)

type fakePlatform struct {
	mu     sync.Mutex
	next   [][]byte
	posted map[string][]byte
	done   chan struct{}
}

func (p *fakePlatform) NextLogRead(ctx context.Context) ([]byte, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if len(p.next) == 0 {
		return nil, nil
	}
	b := p.next[0]
	p.next = p.next[1:]
	return b, nil
}

func (p *fakePlatform) PostLogReply(ctx context.Context, id string, body []byte) error {
	p.mu.Lock()
	p.posted[id] = body
	n := len(p.posted)
	p.mu.Unlock()
	if n == 2 {
		close(p.done)
	}
	return nil
}

// The loop answers a request with a redacted reply, a bound refusal with its code, and ignores a
// request whose id is not the platform's shape.
func TestServeAnswersRequestsAndRefusals(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "login password=hunter2x"))
	ok := `{"id":"aaaaaaaaaaaaaaaa","query":{"kind":"file","ref":"/var/log/x.log","limit":10}}`
	bad := `{"id":"bbbbbbbbbbbbbbbb","query":{"kind":"file","ref":"/var/log/x.log","limit":10,"regex":"(unclosed"}}`
	wrong := `{"id":"../etc","query":{"kind":"file","ref":"/x","limit":1}}`
	p := &fakePlatform{next: [][]byte{[]byte(wrong), []byte(ok), []byte(bad)}, posted: map[string][]byte{}, done: make(chan struct{})}
	ctx, cancel := context.WithCancel(context.Background())
	go Reader{Backend: f, Limits: DefaultLimits()}.Serve(ctx, p)
	select {
	case <-p.done:
	case <-time.After(5 * time.Second):
		t.Fatal("no answers")
	}
	cancel()
	var a, b struct {
		Reply *Reply
		Error *errorBody
	}
	json.Unmarshal(p.posted["aaaaaaaaaaaaaaaa"], &a)
	json.Unmarshal(p.posted["bbbbbbbbbbbbbbbb"], &b)
	if a.Reply == nil || len(a.Reply.Lines) != 1 || strings.Contains(a.Reply.Lines[0].Text, "hunter2x") {
		t.Fatalf("%s", p.posted["aaaaaaaaaaaaaaaa"])
	}
	if b.Error == nil || b.Error.Code != "regex_invalid" || len(p.posted) != 2 {
		t.Fatalf("%s", p.posted["bbbbbbbbbbbbbbbb"])
	}
}
