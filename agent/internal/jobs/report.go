package jobs

import (
	"errors"
	"io/fs"
)

// ApprovalKeys is what the agent tells SHISO about the yes for this server, for people to read: nothing rests on it.
// Empty: no order of SHISO's counts here. nil: nobody can tell now.
func ApprovalKeys() []string { return here.approvalKeys() }

func (s server) approvalKeys() []string {
	y, err := s.readYes()
	var unread *fs.PathError
	switch {
	case err == nil:
		return y.Keys
	case errors.Is(err, errNoAnswer), errors.As(err, &unread) && !errors.Is(err, fs.ErrNotExist):
		return nil
	}
	return []string{}
}
