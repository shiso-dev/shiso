package logs

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"regexp"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// Platform is the two routes of agent-v1.md E.7.
type Platform interface {
	NextLogRead(ctx context.Context) ([]byte, error)
	PostLogReply(ctx context.Context, id string, body []byte) error
}

var requestID = regexp.MustCompile(`^[a-f0-9]{16}$`)

const (
	replyTimeout = 10 * time.Second
	retryAfter   = 5 * time.Second // after a failed poll: the platform may be down
)

type request struct {
	ID    string `json:"id"`
	Query Query  `json:"query"`
}

type errorBody struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type replyDoc struct {
	Reply *Reply     `json:"reply,omitempty"`
	Error *errorBody `json:"error,omitempty"`
}

// Answer reads for one request and returns the reply document: the reply, or the reason it was
// refused. A helper refusal keeps its code, so the platform can say what to enable.
func (r Reader) Answer(ctx context.Context, q Query) []byte {
	rep, err := r.Read(ctx, q)
	doc := replyDoc{Reply: &rep}
	var refused *Refused
	var hel *helper.Error
	switch {
	case errors.As(err, &refused):
		doc = replyDoc{Error: &errorBody{refused.Code, refused.Message}}
	case errors.As(err, &hel):
		doc = replyDoc{Error: &errorBody{hel.Code, hel.Message}}
	case err != nil:
		doc = replyDoc{Error: &errorBody{"unavailable", "the agent could not read this source"}}
	}
	b := encode(doc)
	if len(b) > r.Limits.MaxReplyBytes { // the bounds make this impossible; the platform would refuse it, so say it instead
		return tooLarge
	}
	return b
}

// tooLarge is the answer to a reply the platform will not take.
var tooLarge = encode(replyDoc{Error: &errorBody{"too_large", "the reply is larger than the platform accepts"}})

// Serve long-polls the platform for read requests until ctx ends, answering one at a time. It
// keeps nothing: a reply is built, posted and dropped. Lines are never logged.
func (r Reader) Serve(ctx context.Context, p Platform) {
	for ctx.Err() == nil {
		body, err := p.NextLogRead(ctx)
		if err != nil {
			select {
			case <-ctx.Done():
			case <-time.After(retryAfter):
			}
			continue
		}
		var req request
		if body == nil || json.Unmarshal(body, &req) != nil || !requestID.MatchString(req.ID) {
			continue
		}
		answer := r.Answer(ctx, req.Query) // first: a slow read must not use up the time for posting
		pctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), replyTimeout)
		var refusal *client.APIError
		if err := p.PostLogReply(pctx, req.ID, answer); errors.As(err, &refusal) && refusal.Status == http.StatusRequestEntityTooLarge {
			p.PostLogReply(pctx, req.ID, tooLarge) // the person is told, not left to wait
		}
		cancel()
	}
}
