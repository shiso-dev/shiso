package discover

import (
	"regexp"
	"strings"
)

// secretName is D1's PASS|SECRET|TOKEN|KEY, plus AUTH (a Traefik basicauth label holds hashes).
// A key or option whose name matches is reported as {"present": true} and its value is dropped.
var secretName = regexp.MustCompile(`(?i)pass|secret|token|key|auth`)

var optionName = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_.-]{0,47}$`)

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
		case len(a) == 2 && a[0] == '-' && a[1] != '-': // -d, -u: a flag; longer single-dash tokens are dropped (mysql -pSECRET)
			if !seen[a] && len(names) < 32 {
				seen[a] = true
				names = append(names, a[1:])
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
