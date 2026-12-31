package statement

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"slices"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/release"
)

const contentPrefix = "shiso-content-v1\n"

var ErrBadContent = &release.Refusal{Code: "bad_content", Msg: "these files have no content number"}

// File is one file of a folder. Path is relative, with "/" between names, in the bytes the disk
// has (they need not be UTF-8). Type is "file", "program" (its owner may run it) or "link". SHA256
// is that of the content, for a link that of its target.
type File struct{ Path, Type, SHA256 string }

// ContentNumber is the SHA-256 over all files, sorted by the bytes of their paths. SHISO calculates
// the same number from its own Git copy (platform/source/git_service/content_number.py).
func ContentNumber(files []File) (string, error) {
	if len(files) == 0 {
		return "", fmt.Errorf("%w: no files", ErrBadContent)
	}
	sorted := slices.Clone(files)
	slices.SortFunc(sorted, func(a, b File) int { return strings.Compare(a.Path, b.Path) })
	total := sha256.New()
	total.Write([]byte(contentPrefix))
	for i, f := range sorted {
		if i > 0 && sorted[i-1].Path == f.Path {
			return "", fmt.Errorf("%w: a path is there twice", ErrBadContent)
		}
		if !cleanPath(f.Path) || !slices.Contains([]string{"file", "program", "link"}, f.Type) || !sha256Re.MatchString(f.SHA256) {
			return "", fmt.Errorf("%w: a path, type or hash is not valid", ErrBadContent)
		}
		// the path comes last and ends in a NUL, which no path holds: two lists never look alike
		fmt.Fprintf(total, "%s %s %s\x00", f.Type, f.SHA256, f.Path)
	}
	return hex.EncodeToString(total.Sum(nil)), nil
}

func cleanPath(path string) bool {
	for _, name := range strings.Split(path, "/") {
		if name == "" || name == "." || name == ".." {
			return false
		}
	}
	return !strings.Contains(path, "\x00")
}
