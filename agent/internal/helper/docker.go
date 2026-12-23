package helper

import (
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"regexp"
	"strings"
)

// Only these Engine API paths, and only GET. No version prefix, no percent-encoding, no other
// query than `all` on the container list: the URL sent to Docker is built here from the matched
// parts, never from the raw request.
var (
	dockerPathRe  = regexp.MustCompile(`^/(version|info|containers/json|containers/[a-f0-9]{12,64}/json)$`)
	dockerQueries = map[string]bool{"": true, "all=true": true, "all=false": true, "all=1": true, "all=0": true}
)

// dockerTarget validates a docker.get path and returns the path and query to request.
func dockerTarget(raw string) (path, query string, ok bool) {
	path, query, hasQuery := strings.Cut(raw, "?")
	if (hasQuery && query == "") || !dockerPathRe.MatchString(path) || !dockerQueries[query] {
		return "", "", false
	}
	return path, query, query == "" || path == "/containers/json"
}

// dockerGet performs one GET against the local Engine socket.
func dockerGet(ctx context.Context, socket string, req Request) Response {
	if req.Method != "" && req.Method != "GET" {
		return fail(CodeRefused, "docker.get is GET only")
	}
	path, query, ok := dockerTarget(req.Path)
	if !ok {
		return fail(CodeRefused, "docker path not allowed")
	}
	if query != "" {
		path += "?" + query
	}
	return engineGet(ctx, socket, path)
}

// engineGet is one bounded GET of a path the helper built itself from checked parts.
func engineGet(ctx context.Context, socket, path string) Response {
	hreq, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://docker"+path, nil)
	if err != nil {
		return fail(CodeRefused, "docker path not allowed")
	}
	hreq.Header.Set("Accept", "application/json")
	hresp, err := dockerClient(socket).Do(hreq)
	if err != nil {
		return fail(CodeUnavailable, "cannot reach the Docker Engine")
	}
	defer hresp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(hresp.Body, MaxDockerBytes+1))
	if err != nil {
		return fail(CodeUnavailable, "cannot read the Docker Engine response")
	}
	if len(body) > MaxDockerBytes {
		return fail(CodeTooLarge, fmt.Sprintf("Docker response is larger than %d bytes", MaxDockerBytes))
	}
	return Response{OK: true, Status: hresp.StatusCode, Data: body}
}

// dockerClient talks to the Engine socket only; it does not follow redirects.
func dockerClient(socket string) *http.Client {
	return &http.Client{
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return (&net.Dialer{}).DialContext(ctx, "unix", socket)
			},
			DisableKeepAlives: true,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}
