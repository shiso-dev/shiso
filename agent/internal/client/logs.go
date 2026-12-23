package client

import (
	"context"
	"net/http"
	"strconv"
)

// Log reads (agent-v1.md E.7) use their own Client, so a 20 s long poll never holds the lock the
// heartbeat and the task loop share.
const (
	nextLogPath = "/agent/v1/logs/next"
)

// NextLogRead long-polls for one read request: its body on 200, nil on 204.
func (c *Client) NextLogRead(ctx context.Context) ([]byte, error) {
	r, err := c.call(ctx, "GET", nextLogPath, nil)
	if err != nil {
		return nil, err
	}
	switch r.status {
	case http.StatusNoContent:
		return nil, nil
	case http.StatusOK:
		return r.body, nil
	}
	return nil, &APIError{Status: r.status, Code: "unexpected_status", Message: "logs/next answered " + strconv.Itoa(r.status)}
}

// PostLogReply answers one read request. The body is a reply document and is never kept here.
func (c *Client) PostLogReply(ctx context.Context, id string, body []byte) error {
	_, err := c.call(ctx, "POST", "/agent/v1/logs/"+id+"/reply", body)
	return err
}
