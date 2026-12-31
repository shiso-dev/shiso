//go:build realhost

package jobs

import (
	"bytes"
	"context"
	"flag"
	"fmt"
	"io"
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

// AllowBackup runs what the setup job runs for a backup, and answers its question: nobody types this command any
// more.
func AllowBackup(answer string, args ...string) (string, error) {
	os.Setenv("PATH", systemPath)
	ctx := context.Background()
	var u backupUnit
	var environment string
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.StringVar(&u.Name, "name", "", "")
	f.StringVar(&environment, "environment", "", "")
	f.StringVar(&u.Service, "unit", "", "")
	f.StringVar(&u.Database, "database", "", "")
	f.StringVar(&u.Folder, "folder", "", "")
	if err := f.Parse(args); err != nil || !jobName.MatchString(u.Name) {
		return "", fmt.Errorf("arguments of the test: %v, name %q", err, u.Name)
	}
	conf, err := ready(ctx, u.unit())
	if err != nil {
		return "", err
	}
	var out bytes.Buffer
	err = here.allowBackup(ctx, u, environment, conf.AgentUser, strings.NewReader(answer+"\n"), &out)
	if err != nil {
		out.WriteString(onTerminal(err))
	}
	return out.String(), err
}

// Trial is what root's job hears of the private check of this list.
func Trial(name string) (string, error) {
	os.Setenv("PATH", systemPath)
	l, err := here.readList(name)
	if err != nil {
		return "", err
	}
	return here.trial(context.Background(), l), nil
}

// AllowRestoreTest runs what the setup job runs for a restore test, with in as the administrator's answer.
func AllowRestoreTest(in io.Reader, args ...string) (string, error) {
	os.Setenv("PATH", systemPath)
	ctx := context.Background()
	var u restoreUnit
	var code several
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.StringVar(&u.Name, "name", "", "")
	f.StringVar(&u.Environment, "environment", "", "")
	f.StringVar(&u.Service, "unit", "", "")
	f.Var(&code, "code", "")
	if err := f.Parse(args); err != nil || !jobName.MatchString(u.Name) {
		return "", fmt.Errorf("arguments of the test: %v, name %q", err, u.Name)
	}
	conf, err := ready(ctx, u.unit())
	if err != nil {
		return "", err
	}
	var out bytes.Buffer
	if err = here.allowRestoreTest(ctx, u, code, conf.AgentUser, in, &out); err != nil {
		out.WriteString(onTerminal(err))
	}
	return out.String(), err
}

// Logins is what the rules of every PostgreSQL of this server say about this system user: the roles as
// "folder:port role", and what cannot be said for sure.
func Logins(system string) (roles, doubts []string, err error) {
	ctx := context.Background()
	all, _, err := here.sockets()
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
