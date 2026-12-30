//go:build realhost

package jobs

import (
	"bytes"
	"context"
	"os"
	"strconv"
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

// Logins is what the rules of every PostgreSQL of this server say about this system user: the roles as
// "folder:port role", and what cannot be said for sure.
func Logins(system string) (roles, doubts []string, err error) {
	ctx := context.Background()
	all, err := here.sockets()
	if err != nil {
		return nil, nil, err
	}
	postgres, err := here.postgresUser(ctx)
	if err != nil {
		return nil, nil, err
	}
	uid, _ := strconv.Atoi(postgres.uid)
	for _, set := range all {
		rules, err := here.readRules(ctx, uid, set)
		if err != nil {
			return nil, nil, err
		}
		found, unsure := rules.rolesOf(system)
		for _, r := range found {
			roles = append(roles, here.serverOf(set)+" "+r)
		}
		for _, d := range unsure {
			doubts = append(doubts, d.why)
		}
	}
	return roles, doubts, nil
}
