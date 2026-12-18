package release

import (
	"fmt"
	"regexp"
	"strconv"
	"strings"
)

// Version is a semantic version major.minor.patch[-prerelease], the form enroll-request.json
// allows. Build metadata (+x) is not accepted.
type Version struct {
	Major, Minor, Patch uint64
	Pre                 []string
}

var versionRe = regexp.MustCompile(`^([0-9]+)\.([0-9]+)\.([0-9]+)(?:-([0-9A-Za-z.-]{1,32}))?$`)

func ParseVersion(s string) (Version, error) {
	m := versionRe.FindStringSubmatch(s)
	if m == nil {
		return Version{}, fmt.Errorf("%q is not major.minor.patch[-prerelease]", s)
	}
	var v Version
	for i, dst := range []*uint64{&v.Major, &v.Minor, &v.Patch} {
		n, err := strconv.ParseUint(m[i+1], 10, 32)
		if err != nil {
			return Version{}, fmt.Errorf("%q: %v", s, err)
		}
		*dst = n
	}
	if m[4] != "" {
		v.Pre = strings.Split(m[4], ".")
	}
	return v, nil
}

// Compare is semantic version precedence: -1, 0 or 1. A prerelease is lower than its release
// (0.2.0-rc.1 < 0.2.0); prerelease identifiers compare left to right, numbers numerically and
// below text, a shorter list below a longer one that starts with it.
func (a Version) Compare(b Version) int {
	for _, p := range [][2]uint64{{a.Major, b.Major}, {a.Minor, b.Minor}, {a.Patch, b.Patch}} {
		if p[0] != p[1] {
			return order(p[0] < p[1])
		}
	}
	switch {
	case len(a.Pre) == 0 && len(b.Pre) == 0:
		return 0
	case len(a.Pre) == 0:
		return 1
	case len(b.Pre) == 0:
		return -1
	}
	for i := 0; i < len(a.Pre) && i < len(b.Pre); i++ {
		if c := compareIdentifier(a.Pre[i], b.Pre[i]); c != 0 {
			return c
		}
	}
	switch {
	case len(a.Pre) == len(b.Pre):
		return 0
	case len(a.Pre) < len(b.Pre):
		return -1
	}
	return 1
}

func compareIdentifier(a, b string) int {
	an, aerr := strconv.ParseUint(a, 10, 64)
	bn, berr := strconv.ParseUint(b, 10, 64)
	switch {
	case aerr == nil && berr == nil:
		if an == bn {
			return 0
		}
		return order(an < bn)
	case aerr == nil:
		return -1
	case berr == nil:
		return 1
	case a == b:
		return 0
	}
	return order(a < b)
}

func order(less bool) int {
	if less {
		return -1
	}
	return 1
}
