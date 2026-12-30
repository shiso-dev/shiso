// Command shiso-agent is the host agent: enroll, run, rotate-key, apply-update, version.
package main

import (
	"context"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/agentcmd"
	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/config"
	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/release"
)

// version is set at build time: -ldflags "-X main.version=1.2.3".
var version = "0.1.0-dev"

// protocol is the range of agent-v1.md this build speaks.
var protocol = client.Range{Min: 1, Max: 1}

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	cmd, args := os.Args[1], os.Args[2:]
	log := slog.New(slog.NewTextHandler(os.Stdout, nil)) // journald captures stdout
	env := agentcmd.Env{Version: version, Protocol: protocol, Log: log, Hook: faultHook()}
	if keys, err := release.Keys(); err == nil { // no valid key: this build never updates
		env.ReleaseKey = keys[0]
		if len(keys) > 1 {
			env.NextReleaseKey = keys[1]
		}
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	var err error
	switch cmd {
	case "version":
		fmt.Printf("shiso-agent %s (protocol %d-%d)\n", version, protocol.Min, protocol.Max)
	case "release-key":
		fmt.Println(release.PublicKey) // what CI compares with agent/release-key.pub
	case "journal-dump":
		if len(args) != 1 {
			usage()
		}
		err = agentcmd.JournalDump(args[0], os.Stdout)
	case "enroll":
		var a agentcmd.EnrollArgs
		if a, err = agentcmd.ParseEnrollArgs(args, os.Getenv, os.Stdin); err == nil {
			var cfg config.Config
			if cfg, err = config.Resolve(a.ConfigPath, a.URL); err == nil {
				env.PreviousURL = os.Getenv(agentcmd.PreviousURLEnv)
				err = agentcmd.Enroll(ctx, env, cfg, a.Token)
			}
		}
	case "run", "rotate-key", "apply-update":
		fs := flagSet(cmd)
		cfgPath := fs.String("config", config.DefaultPath, "path of agent.toml")
		healthTimeout := fs.Duration("health-timeout", 90*time.Second, "apply-update: how long the new agent has to report healthy")
		fs.Parse(args)
		var cfg config.Config
		if cfg, err = config.Load(*cfgPath); err == nil {
			switch cmd {
			case "run":
				err = agentcmd.Run(ctx, env, cfg)
			case "rotate-key":
				err = agentcmd.RotateKey(ctx, env, cfg)
			default:
				err = agentcmd.ApplyUpdate(ctx, env, cfg, *healthTimeout)
			}
		}
	case "job":
		if len(args) > 0 && args[0] != "run" {
			err = jobs.Command(ctx, args, os.Stdin, os.Stdout)
			break
		}
		// The agent reads the output of `job run`: JSON lines only, and no error text of ours.
		code := agentcmd.Job(ctx, args, os.Getenv, os.Stdout)
		if code == agentcmd.ExitUsage && len(args) < 3 {
			usage()
		}
		os.Exit(code)
	case "helper-status":
		err = helper.RunStatus(ctx, args, os.Stdout)
	default:
		usage()
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "shiso-agent:", err)
		os.Exit(agentcmd.Code(err))
	}
}

func flagSet(name string) *flag.FlagSet { return flag.NewFlagSet(name, flag.ExitOnError) }

func usage() {
	fmt.Fprintln(os.Stderr, "usage: shiso-agent enroll [--url U] [--token-stdin] | run | rotate-key | apply-update [--health-timeout D] | job allow server|databases|backup|restoretest ... | job list | job last | job remove server|databases ... | job remove backup|deploy|restoretest --name N | job run backup|deploy ... | helper-status [--socket S] | journal-dump FILE | release-key | version  (enroll reads the token from $SHISO_ENROLL_TOKEN or stdin)  [--config /etc/shiso-agent/agent.toml]")
	os.Exit(agentcmd.ExitUsage)
}
