package discover

import (
	"regexp"
	"strings"
)

var versionInfoRe = regexp.MustCompile(`(?m)^version_info\s*=\s*\(\s*(\d+)\s*,\s*(\d+)`)

// releaseVersion reads `version_info = (18, 0, ...)` from release.py with a regular expression;
// the file is never imported or executed.
func releaseVersion(data []byte) (string, bool) {
	m := versionInfoRe.FindSubmatch(data)
	if m == nil {
		return "", false
	}
	return string(m[1]) + "." + string(m[2]), true
}

var (
	imageVersionRe = regexp.MustCompile(`(?:^|[^0-9.])(\d{2}(?:\.\d)?)(?:[^0-9.]|$)`)
	imageEditionRe = regexp.MustCompile(`(?i)(?:^|[^a-z])(enterprise|community)(?:[^a-z]|$)`)
)

// imageIdentity is D10: the Odoo version and edition of a Compose runtime come from the image name
// and tag only. The registry, a digest and the repository path are not read for either (the last
// path element is the name). ok is false when the name does not mention odoo at all. A name that
// says no version or edition gives "unknown" for that field ("odoo-19-combine" is version 19,
// edition unknown).
func imageIdentity(ref string) (version, edition string, ok bool) {
	ref, _, _ = strings.Cut(ref, "@")
	name, tag := ref, ""
	if i := strings.LastIndex(ref, ":"); i > strings.LastIndex(ref, "/") {
		name, tag = ref[:i], ref[i+1:]
	}
	name = name[strings.LastIndex(name, "/")+1:]
	if !strings.Contains(strings.ToLower(name), "odoo") {
		return "unknown", "unknown", false
	}
	version = "unknown"
	for _, s := range []string{name, tag} {
		if m := imageVersionRe.FindStringSubmatch(s); m != nil {
			version = m[1]
			break
		}
	}
	edition = "unknown"
	if m := imageEditionRe.FindStringSubmatch(name + " " + tag); m != nil {
		edition = strings.ToLower(m[1])
	}
	return version, edition, true
}
