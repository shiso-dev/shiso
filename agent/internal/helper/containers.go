package helper

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"regexp"
)

// containerNameRe is Docker's own rule for a container name, with a length limit (the longest
// name discovery reports). Nothing it accepts means anything in a URL path.
var containerNameRe = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,127}$`)

// containerIDRe is the full ID the Engine returns; only such an ID goes into a URL that acts.
var containerIDRe = regexp.MustCompile(`^[a-f0-9]{64}$`)

// ValidContainerName says whether a name has the shape the allow lists and requests use.
func ValidContainerName(name string) bool { return containerNameRe.MatchString(name) }

// resolveContainer is the one way a request reaches a container: the name must be on
// this list, and the answer is the full ID it has now. Nothing is kept between requests. The Engine
// also takes IDs and ID prefixes, so the Name it returns must be the allowed name itself. The
// inspect document holds the container's environment: only Id and Name are decoded, and nothing
// of it goes into an error.
func resolveContainer(ctx context.Context, socket string, allowed []string, name string) (string, *Error) {
	refused := &Error{CodeRefused, "container not allowed"}
	if !ValidContainerName(name) || !contains(allowed, name) {
		return "", refused
	}
	resp := engineGet(ctx, socket, "/containers/"+name+"/json")
	switch {
	case !resp.OK:
		return "", &Error{resp.Error, resp.Message}
	case resp.Status == http.StatusNotFound:
		return "", &Error{CodeNotFound, "the container does not exist"}
	case resp.Status != http.StatusOK:
		return "", &Error{CodeUnavailable, fmt.Sprintf("the Docker Engine answered %d", resp.Status)}
	}
	var c struct{ Id, Name string }
	if json.Unmarshal(resp.Data, &c) != nil || !containerIDRe.MatchString(c.Id) {
		return "", &Error{CodeUnavailable, "the Docker Engine reply has no container"}
	}
	if c.Name != "/"+name {
		return "", refused
	}
	return c.Id, nil
}
