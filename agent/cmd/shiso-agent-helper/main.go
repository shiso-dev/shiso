// Command shiso-agent-helper is the root-owned, read-only helper of the host agent (decision 0022).
// It listens on a unix socket, serves only the user shiso-agent, and answers six fixed request
// types (helper.status, file.read, dir.list, docker.get, systemd.show, systemd.list). It never
// changes anything.
package main

import (
	"context"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"os/user"
	"strconv"
	"syscall"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// version is set at build time: -ldflags "-X main.version=1.2.3".
var version = "0.1.0-dev"

func main() {
	fs := flag.NewFlagSet("shiso-agent-helper", flag.ExitOnError)
	cfgPath := fs.String("config", helper.DefaultConfig, "path of helper.toml")
	socket := fs.String("socket", helper.DefaultSocket, "path of the unix socket")
	showVersion := fs.Bool("version", false, "print the version and exit")
	fs.Parse(os.Args[1:])
	if *showVersion {
		fmt.Println("shiso-agent-helper", version)
		return
	}
	if err := run(*cfgPath, *socket); err != nil {
		fmt.Fprintln(os.Stderr, "shiso-agent-helper:", err)
		os.Exit(1)
	}
}

func run(cfgPath, socket string) error {
	if os.Geteuid() != 0 {
		return fmt.Errorf("must run as root (it is the root-owned read helper)")
	}
	cfg, err := helper.LoadConfig(cfgPath)
	if err != nil {
		return err
	}
	u, err := user.Lookup(cfg.AgentUser)
	if err != nil {
		return fmt.Errorf("agent user: %w", err)
	}
	uid, _ := strconv.ParseUint(u.Uid, 10, 32)
	gid, _ := strconv.Atoi(u.Gid)
	ln, err := helper.Listen(socket, gid)
	if err != nil {
		return err
	}
	log := slog.New(slog.NewTextHandler(os.Stdout, nil)) // journald captures stdout
	log.Info("listening", "socket", socket, "version", version, "agent_user", cfg.AgentUser,
		"allow_paths", cfg.AllowPaths, "docker_socket", cfg.DockerSocket)
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	return helper.NewServer(cfg, version, uint32(uid), log).Serve(ctx, ln)
}
