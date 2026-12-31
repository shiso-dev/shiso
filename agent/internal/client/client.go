// Package client talks to the platform: signed heartbeats and task polling (agent-v1.md
// sections 3, 6.2, 6.3, 9.2 and 12). It executes nothing; a received task is handed to OnTask.
package client

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/sample"
	"github.com/shiso-dev/shiso/agent/internal/signing"
)

const (
	PollMin            = 3 * time.Second
	PollMax            = 5 * time.Second
	HeartbeatEvery     = 30 * time.Second // +-20 % jitter
	BackoffMax         = 60 * time.Second
	UnsupportedRetry   = time.Hour // 426 with no overlap: never faster than once an hour
	AuthFailureWait    = 60 * time.Second
	maxResponseBytes   = 1 << 20
	heartbeatPath      = "/agent/v1/heartbeat"
	nextTaskPath       = "/agent/v1/tasks/next"
	defaultHTTPTimeout = 30 * time.Second
)

// Range is a protocol version range {min, max}.
type Range struct {
	Min int `json:"min"`
	Max int `json:"max"`
}

// Clock is time as the loop sees it; tests replace it with a virtual one.
type Clock interface {
	Now() time.Time
	Sleep(ctx context.Context, d time.Duration) error
}

type realClock struct{}

func (realClock) Now() time.Time { return time.Now() }
func (realClock) Sleep(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

// Options configure a Client. Zero HTTP, Clock and Log get defaults.
type Options struct {
	BaseURL      string // scheme://host[:port], no path
	AgentID      string
	Key          ed25519.PrivateKey
	MachineID    string
	AgentVersion string
	Protocol     Range  // the range this agent speaks
	PreviousURL  string // enrol only: the platform this server belonged to before, or ""
	HTTP         *http.Client
	Clock        Clock
	Log          *slog.Logger
	// OnTask receives the body of a 200 tasks/next response. A non-nil error is fatal: the loop
	// ends with it (the wrong-host rule).
	OnTask func(ctx context.Context, body []byte) error
	// Unfinished lists the journal entries the heartbeat reports (section 6.2); nil means none.
	Unfinished func() []Unfinished
	// ApprovalKeys is what the heartbeat says about the yes for this server: empty means none, nil says nothing.
	ApprovalKeys func() (keys []string, since string)
	// Hold, when it returns true, pauses polling for tasks (heartbeats go on): an agent in probation
	// after an update takes no work until the updater confirms it (decision 0033).
	Hold func() bool
	// Samples is the agent's sampler: its queued readings travel with the heartbeat, and the reply
	// gives it the probe list and interval. nil sends none.
	Samples Samples
	// OnHeartbeat runs after each successful heartbeat of the main loop.
	OnHeartbeat func()
	// ReloadKey is asked for another key after invalid_signature: the key was replaced, or a renewal
	// ended without its answer. A different key is adopted and the request retried.
	ReloadKey func(ctx context.Context, refused ed25519.PrivateKey) ed25519.PrivateKey
}

// Samples is what the heartbeat needs from the sampler (package sample).
type Samples interface {
	Pending() ([]sample.Sample, int64)
	Ack(sent []sample.Sample, dropped int64)
	Configure(probes []json.RawMessage, intervalS int)
}

type Client struct {
	Options
	sampling    bool         // the platform answered with `interval_s`: it takes `samples`
	takesServer bool         // the platform answered with `takes_server`: it takes `server`
	skewMs      atomic.Int64 // server time minus agent clock, from the latest measurement; 0 before the first
	version     int          // Shiso-Agent-Protocol value in use
	platform    *Range
	failures    int
	// mu serialises requests: the main loop and the result reporter share one client, and call
	// changes the key, the protocol version and the platform range.
	mu        sync.Mutex
	authFails int
}

func New(o Options) *Client {
	if o.HTTP == nil {
		o.HTTP = &http.Client{Timeout: defaultHTTPTimeout}
	}
	// A signed request must never be replayed to a redirect target.
	o.HTTP.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	if o.Clock == nil {
		o.Clock = realClock{}
	}
	if o.Log == nil {
		o.Log = slog.Default()
	}
	if o.OnTask == nil {
		o.OnTask = func(_ context.Context, body []byte) error {
			o.Log.Info("task received; nothing executes it in this configuration", "bytes", len(body))
			return nil
		}
	}
	return &Client{Options: o, version: o.Protocol.Max}
}

// APIError is a non-2xx platform answer (agent-v1.md section 9.1).
type APIError struct {
	Status       int
	Code         string
	Message      string
	ServerTimeMS *int64
	Supported    *Range
	RetryAfter   time.Duration
}

func (e *APIError) Error() string {
	return fmt.Sprintf("platform answered %d %s: %s", e.Status, e.Code, e.Message)
}

// signError is a local fault (bad key or id): retrying cannot help.
type signError struct{ error }

type response struct {
	status         int
	body           []byte
	sent, received time.Time
}

// attempt sends one signed request with a fresh nonce.
func (c *Client) attempt(ctx context.Context, method, target string, body []byte) (*response, error) {
	nonce, err := signing.NewNonce()
	if err != nil {
		return nil, signError{err}
	}
	created := (c.Clock.Now().UnixMilli() + c.skewMs.Load()) / 1000 // floor: unix ms are positive
	signed, err := signing.Sign(c.Key, signing.Params{KeyID: c.AgentID, Created: created, Nonce: nonce},
		method, target, body, strconv.Itoa(c.version))
	if err != nil {
		return nil, signError{err}
	}
	req, err := http.NewRequestWithContext(ctx, method, c.BaseURL+target, bytes.NewReader(body))
	if err != nil {
		return nil, signError{err}
	}
	signed.SetHeaders(req.Header)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	r := &response{sent: c.Clock.Now()}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return r, err
	}
	defer resp.Body.Close()
	r.received = c.Clock.Now()
	r.status = resp.StatusCode
	if r.body, err = io.ReadAll(io.LimitReader(resp.Body, maxResponseBytes)); err != nil {
		return r, err
	}
	if resp.StatusCode >= 300 {
		return r, parseAPIError(resp, r.body)
	}
	return r, nil
}

func parseAPIError(resp *http.Response, body []byte) *APIError {
	e := &APIError{Status: resp.StatusCode}
	var env struct {
		Error struct {
			Code         string `json:"code"`
			Message      string `json:"message"`
			ServerTimeMS *int64 `json:"server_time_ms"`
			Supported    *Range `json:"supported_protocol"`
		} `json:"error"`
	}
	if json.Unmarshal(body, &env) == nil {
		e.Code, e.Message, e.ServerTimeMS, e.Supported = env.Error.Code, env.Error.Message, env.Error.ServerTimeMS, env.Error.Supported
	}
	if secs, err := strconv.Atoi(resp.Header.Get("Retry-After")); err == nil && secs > 0 {
		e.RetryAfter = time.Duration(secs) * time.Second
	}
	return e
}

// call is attempt plus the one immediate retry the protocol allows with a new nonce: after
// timestamp_out_of_window (re-measure skew from server_time_ms), replayed_nonce, or a 426
// whose range overlaps ours (use the highest common version).
func (c *Client) call(ctx context.Context, method, target string, body []byte) (*response, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	r, err := c.attempt(ctx, method, target, body)
	var ae *APIError
	if !errors.As(err, &ae) {
		return r, err
	}
	switch {
	case ae.Code == "timestamp_out_of_window" && ae.ServerTimeMS != nil:
		c.skewMs.Store(*ae.ServerTimeMS - r.sent.UnixMilli()) // the send time stands in for the midpoint
		c.Log.Warn("clock outside the platform window; corrected from server_time_ms", "skew_ms", c.skewMs.Load())
	case ae.Code == "replayed_nonce":
	case ae.Code == "invalid_signature" && c.ReloadKey != nil:
		k := c.ReloadKey(ctx, c.Key)
		if k == nil || k.Equal(c.Key) {
			return r, err
		}
		c.Key = k
		c.Log.Info("the key file changed (key rotation); using the key the platform holds")
	case ae.Code == "unsupported_protocol" && ae.Supported != nil:
		v := min(c.Protocol.Max, ae.Supported.Max)
		if v < max(c.Protocol.Min, ae.Supported.Min) || v == c.version {
			return r, err
		}
		c.version = v
		c.Log.Info("switching protocol version", "version", v)
	default:
		return r, err
	}
	return c.attempt(ctx, method, target, body)
}

type heartbeatBody struct {
	AgentVersion string          `json:"agent_version"`
	MachineID    string          `json:"machine_id"`
	Protocol     Range           `json:"protocol"`
	ClockSkewMS  int64           `json:"clock_skew_ms"`
	Unfinished   []Unfinished    `json:"unfinished"`
	Samples      []sample.Sample `json:"samples,omitempty"`
	Dropped      int64           `json:"dropped,omitempty"`
	Server       *serverState    `json:"server,omitempty"`
}

// serverState is the yes for the server as the agent reads it now.
type serverState struct {
	ApprovalKeys []string `json:"approval_keys"`   // empty: no order counts here
	Since        string   `json:"since,omitempty"` // of the yes, by the server's own clock
}

// Heartbeat posts one heartbeat and measures the clock skew from its response:
// skew = server_time_ms - (t0 + t1) / 2, t0 and t1 on the uncorrected local clock.
func (c *Client) Heartbeat(ctx context.Context) error {
	unfinished := []Unfinished{}
	if c.Unfinished != nil {
		if list := c.Unfinished(); list != nil {
			unfinished = list
		}
	}
	hb := heartbeatBody{
		AgentVersion: c.AgentVersion, MachineID: c.MachineID, Protocol: c.Protocol,
		ClockSkewMS: c.skewMs.Load(), Unfinished: unfinished,
	}
	if c.Samples != nil && c.sampling { // an older platform refuses fields it does not know
		hb.Samples, hb.Dropped = c.Samples.Pending()
	}
	if c.ApprovalKeys != nil && c.takesServer { // as with samples
		if keys, since := c.ApprovalKeys(); keys != nil {
			hb.Server = &serverState{keys, since}
		}
	}
	body, _ := json.Marshal(hb)
	r, err := c.call(ctx, "POST", heartbeatPath, body)
	if err != nil {
		var ae *APIError
		refused := errors.As(err, &ae) && ae.Status == http.StatusBadRequest
		if refused && hb.Server != nil {
			c.takesServer = false // an older platform, after a rollback; the samples wait for the next one
		} else if refused && len(hb.Samples) > 0 {
			// An older platform (after a rollback) refuses the new fields: stop sending them and
			// drop the batch, so a bad sample can never block heartbeats.
			c.sampling = false
			c.Samples.Ack(hb.Samples, hb.Dropped)
		}
		return err
	}
	var hr struct {
		ServerTimeMS int64             `json:"server_time_ms"`
		Protocol     *Range            `json:"protocol"`
		IntervalS    *int              `json:"interval_s"`
		Probes       []json.RawMessage `json:"probes"`
		TakesServer  bool              `json:"takes_server"`
	}
	if err := json.Unmarshal(r.body, &hr); err != nil || hr.ServerTimeMS == 0 {
		return fmt.Errorf("heartbeat response is not the documented JSON: %v", err)
	}
	c.skewMs.Store(hr.ServerTimeMS - (r.sent.UnixMilli()+r.received.UnixMilli())/2)
	c.takesServer = hr.TakesServer // asked again on every reply
	if c.Samples != nil {
		c.Samples.Ack(hb.Samples, hb.Dropped) // only a 200 empties the queue
		c.sampling = hr.IntervalS != nil      // asked again on every reply
		if hr.IntervalS != nil {
			c.Samples.Configure(hr.Probes, *hr.IntervalS)
		}
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if hr.Protocol != nil {
		c.platform = hr.Protocol
		if v := min(c.Protocol.Max, hr.Protocol.Max); v >= max(c.Protocol.Min, hr.Protocol.Min) {
			c.version = v
		}
	}
	c.Log.Debug("heartbeat ok", "skew_ms", c.skewMs.Load(), "protocol", c.version)
	return nil
}

// NextTask asks for work: the envelope body on 200, nil on 204.
func (c *Client) NextTask(ctx context.Context) ([]byte, error) {
	r, err := c.call(ctx, "GET", nextTaskPath, nil)
	if err != nil {
		return nil, err
	}
	switch r.status {
	case http.StatusNoContent:
		return nil, nil
	case http.StatusOK:
		return r.body, nil
	}
	return nil, &APIError{Status: r.status, Code: "unexpected_status", Message: "tasks/next answered " + strconv.Itoa(r.status)}
}

// PollInterval is uniform in [3 s, 5 s] (D3).
func PollInterval() time.Duration {
	return PollMin + time.Duration(rand.Int64N(int64(PollMax-PollMin)+1))
}

// HeartbeatInterval is 30 s with +-20 % uniform jitter.
func HeartbeatInterval() time.Duration {
	return HeartbeatEvery*4/5 + time.Duration(rand.Int64N(int64(HeartbeatEvery*2/5)+1))
}

// backoff is full jitter below an exponential cap: 1 s, 2 s, 4 s ... 60 s.
func backoff(failures int) time.Duration {
	ceiling := BackoffMax
	if failures < 7 {
		ceiling = min(BackoffMax, time.Second<<(failures-1))
	}
	return time.Duration(rand.Int64N(int64(ceiling))) + 1
}

// classify turns a failure into a wait, or says it is fatal (the loop stops with the error).
func (c *Client) classify(err error) (wait time.Duration, fatal bool) {
	var se signError
	var ae *APIError
	switch {
	case errors.As(err, &se):
		return 0, true
	case !errors.As(err, &ae):
		c.failures++ // network error, timeout, unreadable body
		return backoff(c.failures), false
	}
	if ae.Status == http.StatusUpgradeRequired {
		supported := "unknown"
		if ae.Supported != nil {
			supported = fmt.Sprintf("%d-%d", ae.Supported.Min, ae.Supported.Max)
		}
		c.Log.Error("platform does not support this agent's protocol; retrying hourly",
			"agent_protocol", fmt.Sprintf("%d-%d", c.Protocol.Min, c.Protocol.Max), "platform_protocol", supported)
		return UnsupportedRetry, false
	}
	switch ae.Code {
	case "agent_revoked", "wrong_host", "invalid_enrollment_token":
		return 0, true
	case "unknown_key", "invalid_signature":
		if c.authFails++; c.authFails >= 2 {
			c.Log.Error("platform keeps refusing this agent's key; re-enrol required", "code", ae.Code)
		}
		return AuthFailureWait, false
	}
	if ae.Status == http.StatusTooManyRequests && ae.RetryAfter > 0 {
		return ae.RetryAfter, false
	}
	c.failures++
	return backoff(c.failures), false
}

// Run is the agent's main loop: a heartbeat at start and every ~30 s, task polls every 3 to 5 s
// and again at once after a task. It returns nil when ctx ends and an error on a fatal answer
// (revoked, wrong host) or a local fault.
func (c *Client) Run(ctx context.Context) error {
	start := c.Clock.Now()
	hbAt, pollAt := start, start
	for ctx.Err() == nil {
		now := c.Clock.Now()
		var err error
		switch {
		case !now.Before(hbAt):
			if err = c.Heartbeat(ctx); err == nil {
				hbAt = now.Add(HeartbeatInterval())
				if c.OnHeartbeat != nil {
					c.OnHeartbeat()
				}
			}
		case !now.Before(pollAt) && c.Hold != nil && c.Hold():
			pollAt = now.Add(PollInterval()) // held: no tasks are asked for
		case !now.Before(pollAt):
			var body []byte
			if body, err = c.NextTask(ctx); err == nil {
				if body != nil {
					if err := c.OnTask(ctx, body); err != nil {
						return err
					}
					pollAt = now // immediately again: the next task or 204
				} else {
					pollAt = now.Add(PollInterval())
				}
			}
		default:
			next := hbAt
			if pollAt.Before(next) {
				next = pollAt
			}
			c.Clock.Sleep(ctx, next.Sub(now))
			continue
		}
		if err == nil {
			c.failures, c.authFails = 0, 0
			continue
		}
		if ctx.Err() != nil {
			break
		}
		var ae *APIError
		if !errors.As(err, &ae) {
			hbAt = now // a connection-level failure: the first request after recovery is a heartbeat (6.2)
		}
		wait, fatal := c.classify(err)
		if fatal {
			return err
		}
		c.Log.Warn("request failed", "error", err, "retry_in", wait.Round(time.Millisecond))
		c.Clock.Sleep(ctx, wait)
	}
	return nil
}

// Unfinished is one entry of the heartbeat's `unfinished` list.
type Unfinished struct {
	TaskID     string `json:"task_id"`
	State      string `json:"state"`
	JournalSeq uint64 `json:"journal_seq"`
}

// Now is the agent's corrected clock: local time plus the measured skew (section 12). Task
// expiry is judged with it.
func (c *Client) Now() time.Time {
	return c.Clock.Now().Add(time.Duration(c.skewMs.Load()) * time.Millisecond)
}

// PostResult reports one journal state of a task (section 6.4). A 2xx is the acknowledgement.
func (c *Client) PostResult(ctx context.Context, taskID string, body []byte) error {
	_, err := c.call(ctx, "POST", "/agent/v1/tasks/"+taskID+"/result", body)
	return err
}

// JobSecrets asks for the values that the job of this task needs (section 6.6). The caller keeps them in
// memory only. An answer that cannot be read is described without a word of it.
func (c *Client) JobSecrets(ctx context.Context, taskID string) (map[string]string, error) {
	r, err := c.call(ctx, "POST", "/agent/v1/tasks/"+taskID+"/job-secrets", nil)
	if err != nil {
		return nil, err
	}
	var answer struct {
		TaskID string            `json:"task_id"`
		Values map[string]string `json:"values"`
	}
	if json.Unmarshal(r.body, &answer) != nil || answer.TaskID != taskID || len(answer.Values) == 0 {
		return nil, errors.New("the answer with the secrets of this task is not the documented JSON")
	}
	return answer.Values, nil
}
