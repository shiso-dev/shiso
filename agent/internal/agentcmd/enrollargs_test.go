package agentcmd

import (
	"strings"
	"testing"
)

const secret = "SECRETSECRETSECRETSECRETSECRETSECRETSECRETSE"

func env(m map[string]string) func(string) string { return func(k string) string { return m[k] } }

func TestTheTokenFlagIsRefusedAndNeverEchoed(t *testing.T) {
	for _, args := range [][]string{
		{"--token", secret},
		{"-token", secret},
		{"--token=" + secret},
		{"--url", "https://p.example.com", "--token", secret, "--token-stdin"},
	} {
		_, err := ParseEnrollArgs(args, env(map[string]string{TokenEnv: "ignored"}), strings.NewReader(secret+"\n"))
		if err == nil || Code(err) != ExitUsage {
			t.Fatalf("%v: got %v (code %d), want a usage error", args, err, Code(err))
		}
		if strings.Contains(err.Error(), secret) {
			t.Fatalf("%v: the error repeats the token: %v", args, err)
		}
		if !strings.Contains(err.Error(), TokenEnv) {
			t.Fatalf("%v: the error must point to %s: %v", args, TokenEnv, err)
		}
	}
}

func TestTheTokenComesFromTheEnvironmentOrStdin(t *testing.T) {
	a, err := ParseEnrollArgs([]string{"--url", "https://p.example.com", "--config", "/x.toml"},
		env(map[string]string{TokenEnv: " " + secret + "\n"}), strings.NewReader(""))
	if err != nil || a.Token != secret || a.URL != "https://p.example.com" || a.ConfigPath != "/x.toml" {
		t.Fatalf("env: %+v %v", a, err)
	}
	a, err = ParseEnrollArgs([]string{"--token-stdin"}, env(nil), strings.NewReader(secret+"\r\nsecond line\n"))
	if err != nil || a.Token != secret {
		t.Fatalf("stdin: %+v %v", a, err)
	}
	a, err = ParseEnrollArgs([]string{"--token-stdin"}, env(nil), strings.NewReader(secret)) // no final newline
	if err != nil || a.Token != secret {
		t.Fatalf("stdin without newline: %+v %v", a, err)
	}
	// stdin wins over the environment when asked for
	if a, _ = ParseEnrollArgs([]string{"--token-stdin"}, env(map[string]string{TokenEnv: "env"}), strings.NewReader("stdin\n")); a.Token != "stdin" {
		t.Fatalf("got %q", a.Token)
	}
}

func TestNoTokenAndStrayArgumentsAreUsageErrors(t *testing.T) {
	for name, args := range map[string][]string{
		"no token":       {"--url", "https://p.example.com"},
		"stray argument": {secret},
		"unknown flag":   {"--bogus"},
		"empty stdin":    {"--token-stdin"},
	} {
		_, err := ParseEnrollArgs(args, env(nil), strings.NewReader(""))
		if Code(err) != ExitUsage {
			t.Errorf("%s: got %v (code %d)", name, err, Code(err))
		}
		if err != nil && strings.Contains(err.Error(), secret) {
			t.Errorf("%s: the error repeats its input: %v", name, err)
		}
	}
}
