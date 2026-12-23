package copydb

import (
	"crypto/sha1"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"regexp"
	"syscall"
)

// StoreName is every name Odoo gives a file: the first two characters of its SHA-1 (three in very
// old databases), a slash, the SHA-1.
var StoreName = regexp.MustCompile(`^[0-9a-f]{2,3}/[0-9a-f]{40}$`)

// Problem is an attachment, or a whole table, that could not be backed up as the database describes it.
type Problem struct {
	Name string `json:"name"`
	// missing, wrong_size, wrong_hash, unsupported_storage (kept outside Odoo's filestore, never opened),
	// left_out (a table that pg_dump leaves out, not an attachment); in a failure also unreadable
	Problem      string  `json:"problem"`
	Attachments  []int64 `json:"attachments"`
	ExpectedSHA1 string  `json:"expected_sha1,omitempty"`
	StoredSHA256 string  `json:"stored_sha256,omitempty"` // of a damaged file, kept as it was
}

// Damaged says that the file is in the backup, but not as the database describes it.
func (p Problem) Damaged() bool { return p.StoredSHA256 != "" }

// Error is a typed failure. Its text is the code alone, so printing it cannot leak anything; the
// detail and the file names are for a file in the backup folder.
type Error struct {
	Code   string
	Detail string
	Files  []Problem
	Major  int // the PostgreSQL version, with pg_dump_version_missing
}

func (e *Error) Error() string { return e.Code }

// FolderError is a write to the backup folder that failed.
func FolderError(err error) error {
	if errors.Is(err, syscall.ENOSPC) || errors.Is(err, syscall.EDQUOT) {
		return &Error{Code: "storage_full"}
	}
	return &Error{Code: "folder_unwritable", Detail: err.Error()}
}

// Sum is what was found while reading a file.
type Sum struct {
	Size         int64
	SHA1, SHA256 string
}

// HashFile reads an open file from its beginning.
func HashFile(f *os.File) (Sum, error) {
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return Sum{}, err
	}
	h1, h256 := sha1.New(), sha256.New()
	n, err := io.Copy(io.MultiWriter(h1, h256), f)
	return Sum{Size: n, SHA1: hex.EncodeToString(h1.Sum(nil)), SHA256: hex.EncodeToString(h256.Sum(nil))}, err
}
