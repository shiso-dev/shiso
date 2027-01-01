//go:build realhost

package jobs

// What a real PostgreSQL does with a database whose copy could never be dropped, and what root's question to it says
// of a broken one. scripts/acceptance/database_copy.sh runs these.

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"testing"
)

func TestCopyPGAClosedDatabaseIsRefusedBeforeItIsWrittenDown(t *testing.T) {
	c, p := together(t)
	c.l.Socket = "db.example.com" // so that it is the body that looks
	p.sql("postgres", "ALTER DATABASE "+quoted("prod")+" ALLOW_CONNECTIONS false")
	if word, database := c.copy(context.Background()); word != "database_unclear" || database != "prod" || c.read(copies41) != "" || p.ours() != "" {
		t.Errorf("%q %q, %q, %q", word, database, c.read(copies41), p.ours())
	}
}

func TestCopyPGATemplateIsRefusedAndItsCopyCanBeDropped(t *testing.T) {
	c, p := together(t)
	p.sql("postgres", "ALTER DATABASE "+quoted("crm")+" IS_TEMPLATE true")
	if word, database := c.copy(context.Background()); word != "copy_not_equal" || database != "crm" {
		t.Fatalf("%q %q", word, database)
	}
	if word, database := c.s.dropCopies(context.Background(), c.l, orderHash, false); word != "" || p.ours() != "" || c.read(copies41) != "" {
		t.Errorf("%q %q, left %q", word, database, p.ours())
	}
}

func TestCopyPGRootIsToldOfABrokenDatabase(t *testing.T) {
	_, p := together(t)
	p.sql("postgres", "UPDATE pg_database SET datconnlimit = -2 WHERE datname = 'prod'")
	var answer struct{ Broken []string }
	text := p.sql("postgres", fmt.Sprintf(roleQuery, "client"))
	if err := json.Unmarshal([]byte(text), &answer); err != nil || !slices.Equal(answer.Broken, []string{"prod"}) {
		t.Errorf("%v %v %s", err, answer.Broken, text)
	}
}
