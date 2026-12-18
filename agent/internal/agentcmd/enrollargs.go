package agentcmd

import (
	"bufio"
	"errors"
	"flag"
	"fmt"
	"io"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/config"
)

// TokenEnv is the environment variable `enroll` reads the token from. Unlike argv, a process's
// environment is readable only by its owner and root (decision 0029).
const TokenEnv = "SHISO_ENROLL_TOKEN"

// EnrollArgs is the parsed command line of `shiso-agent enroll`. The token is never part of it
// when it comes from the command line, because there is no way to give it there.
type EnrollArgs struct {
	ConfigPath string
	URL        string
	Token      string
}

// ParseEnrollArgs reads the flags of `enroll` and the token from stdin (--token-stdin) or from
// the environment. A --token flag is refused with a message that does not repeat its value: a
// token on a command line is readable by every local user for as long as the process runs.
func ParseEnrollArgs(args []string, getenv func(string) string, stdin io.Reader) (EnrollArgs, error) {
	fs := flag.NewFlagSet("enroll", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	var a EnrollArgs
	fs.StringVar(&a.ConfigPath, "config", config.DefaultPath, "path of agent.toml")
	fs.StringVar(&a.URL, "url", "", "platform URL (default: platform_url from the config)")
	fromStdin := fs.Bool("token-stdin", false, "read the token from the first line of stdin")
	fs.String("token", "", "refused: see "+TokenEnv)
	if err := fs.Parse(args); err != nil {
		return EnrollArgs{}, &ExitError{ExitUsage, fmt.Errorf("enroll: %v", err)}
	}
	if fs.NArg() > 0 {
		return EnrollArgs{}, &ExitError{ExitUsage, errors.New("enroll: unexpected arguments")}
	}
	given := false
	fs.Visit(func(f *flag.Flag) { given = given || f.Name == "token" })
	if given {
		return EnrollArgs{}, &ExitError{ExitUsage, errors.New("enroll: --token is not accepted, because a command line " +
			"is visible to every local user; set " + TokenEnv + " or use --token-stdin")}
	}
	if *fromStdin {
		line, err := bufio.NewReader(io.LimitReader(stdin, 4096)).ReadString('\n')
		if err != nil && !errors.Is(err, io.EOF) {
			return EnrollArgs{}, err
		}
		a.Token = strings.TrimSpace(line)
	} else {
		a.Token = strings.TrimSpace(getenv(TokenEnv))
	}
	if a.Token == "" {
		return EnrollArgs{}, &ExitError{ExitUsage, errors.New("enroll: no token; set " + TokenEnv + " or use --token-stdin")}
	}
	return a, nil
}
