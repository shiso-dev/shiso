//go:build a7test

package main

import (
	"fmt"
	"os"
)

// fault is set at build time (-X main.fault=...) for the acceptance script's "broken new
// release". These builds are made with -tags a7test and never ship.
//
//	exit          the agent dies as soon as it starts
//	migrate-exit  it opens the journal (which migrates it to the test-only schema 2), then dies
//	unhealthy     it runs and heartbeats normally but never tells the updater it is healthy
var fault string

func faultHook() func(string) error {
	return func(point string) error {
		switch {
		case fault == "exit" && point == "start", fault == "migrate-exit" && point == "journal-opened":
			fmt.Fprintln(os.Stderr, "shiso-agent: a7test fault:", fault)
			return fmt.Errorf("a7test fault %s", fault)
		case fault == "unhealthy" && point == "health":
			return fmt.Errorf("a7test fault %s", fault)
		}
		return nil
	}
}
