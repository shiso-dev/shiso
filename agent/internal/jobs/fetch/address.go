package fetch

import (
	"net/url"
	"path"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

// The addresses that SHISO's own Git service takes (platform/source/git_service/rules.py).
const (
	labelRe = `[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?`
	hostRe  = `(?P<host>` + labelRe + `(?:\.` + labelRe + `)*)`
	portRe  = `(?::(?P<port>[1-9][0-9]{0,4}))?`
	userRe  = `[A-Za-z0-9_][A-Za-z0-9._-]{0,63}@`
	pathRe  = `[A-Za-z0-9._~%+/-]{0,500})$`
)

var addressForms = []struct {
	ssh  bool
	form *regexp.Regexp
}{
	{false, regexp.MustCompile(`^https://` + hostRe + portRe + `/(?P<path>[A-Za-z0-9._~]` + pathRe)},
	{true, regexp.MustCompile(`^ssh://` + userRe + hostRe + portRe + `/(?P<path>[A-Za-z0-9._~]` + pathRe)},
	{true, regexp.MustCompile(`^` + userRe + hostRe + `:(?P<port>)(?P<path>[A-Za-z0-9._~/]` + pathRe)},
}

type address struct {
	ssh        bool
	host, port string // port is empty for the usual one
	path       string // the same for every spelling of one repository
}

// place says which repository it is, whatever the address looks like: as SHISO's `source.addresses.place`.
func (a address) place() string { return a.host + "/" + a.path }

// hostLine is how a known_hosts file names the host.
func (a address) hostLine() string {
	if a.port == "" {
		return a.host
	}
	return "[" + a.host + "]:" + a.port
}

var slashes = regexp.MustCompile(`/+`)

func parseAddress(text string) (address, bool) {
	for _, f := range addressForms {
		m := f.form.FindStringSubmatch(text)
		if m == nil {
			continue
		}
		a := address{ssh: f.ssh, host: strings.ToLower(m[f.form.SubexpIndex("host")]), port: m[f.form.SubexpIndex("port")]}
		if f.ssh && a.port == "22" || !f.ssh && a.port == "443" {
			a.port = ""
		}
		// As SHISO: a broken "%" or bytes that are no text name no repository.
		path, err := url.PathUnescape(m[f.form.SubexpIndex("path")])
		if err != nil || !utf8.ValidString(path) {
			return address{}, false
		}
		a.path = strings.TrimSuffix(strings.Trim(slashes.ReplaceAllString(path, "/"), "/"), ".git")
		return a, a.path != "" && len(a.port) <= 5 && (len(a.port) < 5 || a.port <= "65535")
	}
	return address{}, false
}

var notInBranch = regexp.MustCompile(`[\s~^:?*\[\\]|\.\.|@\{|//`)

// isBranch is `is_branch` of rules.py: this program puts refs/heads/ in front, so refs/pull/1/head is no branch.
func isBranch(name string) bool {
	if !utf8.ValidString(name) || name == "" || len(name) > 250 || name == "@" || name == "HEAD" || notInBranch.MatchString(name) ||
		strings.HasPrefix(name, "-") || strings.HasPrefix(name, "/") || strings.HasPrefix(name, "refs/") || strings.HasSuffix(name, "/") || strings.HasSuffix(name, ".") ||
		strings.ContainsFunc(name, func(r rune) bool { return !unicode.IsPrint(r) || r == utf8.RuneError }) {
		return false
	}
	for _, part := range strings.Split(name, "/") {
		if strings.HasPrefix(part, ".") || strings.HasSuffix(part, ".lock") {
			return false
		}
	}
	return true
}

// Places says whether the job can read each address, and no two name one repository: nobody could say which of the two
// a submodule means. The command that writes the list asks too.
func Places(addresses []string) bool {
	seen := map[string]bool{}
	for _, text := range addresses {
		a, good := parseAddress(text)
		if !good || seen[a.place()] {
			return false
		}
		seen[a.place()] = true
	}
	return true
}

// relative is an address in .gitmodules that begins at the main repository's: `RELATIVE` of rules.py.
var relative = regexp.MustCompile(`^(?:\.\.?/)+([A-Za-z0-9._~]` + pathRe)

// modulePlace says which repository an address in .gitmodules means, "" for none: as `_place` of source/reading.py. It
// allows nothing: the server's list has to have that repository.
func modulePlace(main address, url string) string {
	after := relative.FindStringSubmatch(url)
	if after == nil {
		// "." and ".." as parts of a path, and "%" in a relative address, are other spellings of another place.
		if a, good := parseAddress(url); good && !slices.ContainsFunc(strings.Split(a.path, "/"), func(part string) bool { return part == "." || part == ".." }) {
			return a.place()
		}
		return ""
	}
	// Behind the leading ones, Git reads an empty part, "." or ".." otherwise than path.Clean. It drops one last "/".
	if strings.Contains(url, "%") || slices.ContainsFunc(strings.Split(strings.TrimSuffix(after[1], "/"), "/"),
		func(part string) bool { return part == "" || part == "." || part == ".." }) {
		return ""
	}
	p := path.Clean(main.path + "/" + url)
	if p == "." || strings.HasPrefix(p, "..") || strings.HasPrefix(p, "/") {
		return ""
	}
	return main.host + "/" + strings.TrimSuffix(p, ".git")
}

// nestedWord is why a submodule of the submodule `outer` refuses the commit, "" when the main repository has that
// repository as a submodule of its own, and the place that the address means. `own` holds those places, and never "".
func nestedWord(own map[string]bool, outer address, url string) (word, place string) {
	switch place = modulePlace(outer, url); {
	case isEnterprise(place):
		return enterprise, place // adding it to the main repository would only be refused there
	case own[place]:
		return "", place
	}
	return moduleInModule, place
}
