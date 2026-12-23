package helper

import (
	"context"
	"path/filepath"
)

// DockerLogs returns the raw log stream (timestamps on, stdout and stderr) of an allowed container;
// generation says which container the name is now; more says older lines were left out.
func (c Client) DockerLogs(ctx context.Context, container string, since, until int64, limit int) (data []byte, generation string, more bool, err error) {
	resp, err := c.do(ctx, Request{Type: TypeDockerLogs, Container: container, Since: since, Until: until, Limit: limit})
	return resp.Data, resp.Generation, resp.Truncated, err
}

// JournalRead returns journalctl's JSON lines for an allowed unit; more says the reply was cut.
func (c Client) JournalRead(ctx context.Context, unit, cursor string, since, until int64, limit int) (data []byte, more bool, err error) {
	resp, err := c.do(ctx, Request{Type: TypeJournalRead, Unit: unit, Cursor: cursor, Since: since, Until: until, Limit: limit})
	return resp.Data, resp.Truncated, err
}

// FileTail is part of an allowed log file: offset -1 is its end.
type FileTail struct {
	Data       []byte
	Start      int64
	Size       int64
	Generation string
}

func (c Client) FileTail(ctx context.Context, path string, offset int64, limit int) (FileTail, error) {
	resp, err := c.do(ctx, Request{Type: TypeFileTail, Path: path, Offset: offset, Limit: limit})
	return FileTail{resp.Data, resp.Start, resp.Size, resp.Generation}, err
}

// NewestFile is the most recently changed file of the directory that matches the pattern's file name.
func (c Client) NewestFile(ctx context.Context, pattern string) (string, error) {
	dir, name := filepath.Split(pattern)
	listing, err := c.ListDir(ctx, filepath.Clean(dir))
	if err != nil {
		return "", err
	}
	best, bestTime := "", int64(-1)
	for _, e := range listing.Entries {
		if ok, _ := filepath.Match(name, e.Name); ok && e.Type == "file" && e.Mtime > bestTime {
			best, bestTime = e.Name, e.Mtime
		}
	}
	if best == "" {
		return "", &Error{Code: CodeNotFound, Message: "no file matches"}
	}
	return filepath.Join(dir, best), nil
}
