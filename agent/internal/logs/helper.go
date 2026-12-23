package logs

import (
	"context"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// HelperBackend reads through the root helper.
type HelperBackend struct{ Client helper.Client }

func (b HelperBackend) DockerLogs(ctx context.Context, name string, since, until int64, limit int) ([]byte, string, bool, error) {
	return b.Client.DockerLogs(ctx, name, since, until, limit)
}

func (b HelperBackend) JournalRead(ctx context.Context, unit, cursor string, since, until int64, limit int) ([]byte, bool, error) {
	return b.Client.JournalRead(ctx, unit, cursor, since, until, limit)
}

func (b HelperBackend) FileTail(ctx context.Context, path string, offset int64, limit int) (Chunk, error) {
	t, err := b.Client.FileTail(ctx, path, offset, limit)
	return Chunk{Data: t.Data, Start: t.Start, Size: t.Size, Generation: t.Generation}, err
}

func (b HelperBackend) Newest(ctx context.Context, pattern string) (string, error) {
	return b.Client.NewestFile(ctx, pattern)
}
