package discover

import (
	"bytes"
	"regexp"
	"slices"
	"strings"
)

// secretName is D1's PASS|SECRET|TOKEN|KEY, plus AUTH (a Traefik basicauth label holds hashes).
// A key or option whose name matches is reported as {"present": true} and its value is dropped.
var secretName = regexp.MustCompile(`(?i)pass|secret|token|key|auth`)

var optionName = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_.-]{0,47}$`)

// portWord is Odoo's port in one word (-p8069): only the option's name is reported.
var portWord = regexp.MustCompile(`^-p\d+$`)

func present(set bool) M { return M{"present": set} }

// describeArgv reports a command line without a single option value: argv[0], the Odoo
// configuration path (`-c`, `--config`), the names of the long options and short flags, and the
// secret-bearing option names as {"present": true}. Positional arguments are dropped. The
// interpreter is argv[0] and is not verified (D10).
func describeArgv(argv []string) M {
	out := M{"interpreter_verified": false}
	if len(argv) == 0 {
		return out
	}
	out["argv0"] = trim(argv[0], 256)
	var names []any
	seen, secret := map[string]bool{}, M{}
	for i := 1; i < len(argv); i++ {
		a := argv[i]
		switch {
		case a == "-c" || a == "--config":
			if i+1 < len(argv) {
				out["config_path"] = trim(argv[i+1], 1024)
				i++
			}
		case strings.HasPrefix(a, "--config="):
			out["config_path"] = trim(a[len("--config="):], 1024)
		case strings.HasPrefix(a, "-c/"): // optparse also takes -c/path
			out["config_path"] = trim(a[2:], 1024)
		case strings.HasPrefix(a, "--"):
			name, _, _ := strings.Cut(a[2:], "=")
			if !optionName.MatchString(name) {
				continue
			}
			if secretName.MatchString(name) {
				secret[name] = present(true)
			} else if !seen[name] && len(names) < 32 {
				seen[name] = true
				names = append(names, name)
			}
		case len(a) == 2 && a[0] == '-' && a[1] != '-' || portWord.MatchString(a): // -d, -u: a flag; longer single-dash tokens are dropped (mysql -pSECRET)
			if !seen[a] && len(names) < 32 {
				seen[a] = true
				names = append(names, a[1:2])
			}
		}
	}
	out["option_names"] = append([]any{}, names...)
	out["secret_options"] = secret
	return out
}

// commandShape reduces a free-form command line (a cron entry, a timer's ExecStart) to an
// allow-list, as describeArgv does for a process: each program name and its option names, never a
// value, a positional argument, an assignment or a redirect. A deny-list cannot know every
// secret-bearing short option (Odoo's -w, mysqldump's -pSECRET), so none is kept.
// `PGPASSWORD=x pg_dump -h db -U odoo acme | gzip > f` becomes `pg_dump -h -U | gzip`.
func commandShape(s string) string {
	var out []string
	program := true
	for _, a := range strings.Fields(s) {
		switch {
		case a == "|" || a == "&&" || a == "||" || a == ";":
			out, program = append(out, a), true
		case strings.Contains(a, "=") && !strings.HasPrefix(a, "-"): // an assignment
		case program:
			out, program = append(out, trim(a, 128)), false
		case strings.HasPrefix(a, "--"):
			if name, _, _ := strings.Cut(a[2:], "="); optionName.MatchString(name) {
				out = append(out, "--"+name)
			}
		case len(a) == 2 && a[0] == '-' && a[1] != '-':
			out = append(out, a)
		}
	}
	return strings.Join(out, " ")
}

// secretWord is a name that says secret; a name may go on after it (DB_PASSWORD_PROD, ssl_key_file).
const secretWord = `(?:pass(?:word|wd)?|pwd|secret|token|api[_-]?key|auth(?:orization)?|key|credentials?)(?:[_.-][A-Za-z0-9_.-]*)?`

// quotedValue is a value in quotes (spaces allowed), also inside JSON that is itself a JSON string:
// `\"x\"`. There a quote inside the value looks like its end, so it goes on while text follows.
const quotedValue = `"(?:[^"\\\r\n]|\\[^\r\n])*"|"[^"\r\n]*"|'[^'\r\n]*'|\\+"[^"\r\n]*"(?:[^\s"',;:&}\])\\][^"\r\n]*")*`

// secretValue is a quoted value or a bare one, which may hold commas.
const secretValue = `(?:` + quotedValue + `|[^\s"';&]+)`

const keyBlock = "[redacted private key]"

// valueRedactions are the patterns for secrets inside free text: a private key block, an
// Authorization or Cookie header, a DSN's password, a token before `@`, a bearer token, a
// PostgreSQL `PASSWORD '...'`, a `--password x` option, and a `name=value` or `"name": "value"`
// pair whose name says secret (a password in a query string included), also when the value is
// on the next, indented line. The one list: discovery output, task output and log reading
// all call RedactText. Order matters: the broad ones come first. A rule runs only when the text
// holds one of its `needs` (lower case), which keeps the common line fast.
var valueRedactions = []struct {
	re    *regexp.Regexp
	with  string
	needs []string
}{
	// The rest of the BEGIN line and the lines that look like a key: a hostile BEGIN (a User-Agent) must not hide the lines after it.
	{regexp.MustCompile(`(?m)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[^\n]*(?:\n[ \t]*(?:[A-Za-z0-9+/=]+|(?:Proc-Type|DEK-Info):[^\r\n]*)?[ \t\r]*$)*(?:\n[ \t]*-----END [A-Z0-9 ]*PRIVATE KEY-----)?`), keyBlock, []string{"-----begin"}},
	{regexp.MustCompile(`\A[A-Za-z0-9+/=\s]+-----END [A-Z0-9 ]*PRIVATE KEY-----`), keyBlock, []string{"-----end"}}, // the end of a block whose start was cut off
	{regexp.MustCompile(`(?i)((?:authorization|(?:set-)?cookie)\\*["']?[ \t]*[:=][ \t]*)[^\r\n]+`), "${1}[redacted]", []string{"authorization", "cookie"}},
	{regexp.MustCompile(`([A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]*):[^\s]+@`), "${1}:[redacted]@", []string{"://"}},
	{regexp.MustCompile(`([A-Za-z][A-Za-z0-9+.-]*://)[^\s:/@]{8,}@`), "${1}[redacted]@", []string{"://"}},
	{regexp.MustCompile(`(?i)(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}`), "${1} [redacted]", []string{"bearer", "basic"}},
	{regexp.MustCompile(`(?i)(\bpassword\s+)(?:'(?:[^'\r\n]|'')*'?|\$\$[^$\r\n]*(?:\$\$)?)`), "${1}'[redacted]'", []string{"password"}},
	{regexp.MustCompile(`(?i)(--[a-z0-9_-]*(?:pass(?:word|wd)?|pwd|secret|token|api[_-]?key)[a-z0-9_-]*)[ \t]+(?:` + quotedValue + `|[^\s-]\S*)`), "${1} [redacted]", []string{"--"}},
	{regexp.MustCompile(`(?i)((?:` + secretWord + `)\\*["']?[ \t]*[:=][ \t]*(?:\r?\n[ \t]+)?)` + secretValue), "${1}[redacted]",
		[]string{"pass", "pwd", "secret", "token", "key", "auth", "credential"}},
}

// RedactText replaces every secret value in s by [redacted]. The number of lines does not change:
// the log reader counts them.
func RedactText(s string) string {
	low := strings.ToLower(s)
	for _, r := range valueRedactions {
		if slices.ContainsFunc(r.needs, func(n string) bool { return strings.Contains(low, n) }) {
			s = replaceKeepingLines(r.re, s, r.with)
		}
	}
	return s
}

// replaceKeepingLines is ReplaceAllString that puts back the line ends a match covered.
func replaceKeepingLines(re *regexp.Regexp, s, with string) string {
	var out []byte
	last := 0
	for _, m := range re.FindAllStringSubmatchIndex(s, -1) {
		out = append(out, s[last:m[0]]...)
		start := len(out)
		out = re.ExpandString(out, with, s, m)
		lost := strings.Count(s[m[0]:m[1]], "\n") - bytes.Count(out[start:], []byte("\n"))
		out = append(out, strings.Repeat("\n", lost)...)
		last = m[1]
	}
	return string(append(out, s[last:]...))
}
