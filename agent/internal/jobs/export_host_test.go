//go:build realhost

package jobs

import (
	"bytes"
	"context"
	"os"
	"strings"
)

// SetupText is the unit of the setup job, for a test of its sandbox.
const SetupText = setupText

// AllowDeploy runs what the setup job runs, and answers its question: nobody types this command any more.
func AllowDeploy(answer string, args ...string) (string, error) {
	os.Setenv("PATH", systemPath)
	ctx, args := context.Background(), append([]string{}, args...)
	l, _, err := deployArguments(args, true)
	if err != nil {
		return "", err
	}
	conf, err := ready(ctx, l.unitName())
	if err != nil {
		return "", err
	}
	var out bytes.Buffer
	err = here.allowDeploy(ctx, args, conf.AgentUser, strings.NewReader(answer+"\n"), &out)
	if err != nil {
		out.WriteString(onTerminal(err))
	}
	return out.String(), err
}
