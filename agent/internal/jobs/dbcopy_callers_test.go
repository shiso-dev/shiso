package jobs

// The functions of the database copy are there, and nothing of the product calls them until the module update does.
// The part that adds the caller takes this test away.

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func TestTheDatabaseCopyHasNoCallerYet(t *testing.T) {
	functions := []string{"copyDatabases", "putDatabasesBack", "dropCopies"}
	declared := map[string]bool{}
	files := token.NewFileSet()
	err := filepath.WalkDir("..", func(path string, e fs.DirEntry, err error) error {
		if err != nil || e.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return err
		}
		f, err := parser.ParseFile(files, path, nil, 0)
		if err != nil {
			return err
		}
		names := map[*ast.Ident]bool{}
		for _, d := range f.Decls {
			if fn, ok := d.(*ast.FuncDecl); ok && slices.Contains(functions, fn.Name.Name) {
				declared[fn.Name.Name], names[fn.Name] = true, true
			}
		}
		// One of the three may use another: what counts is a use from anywhere else.
		for _, d := range f.Decls {
			if fn, ok := d.(*ast.FuncDecl); ok && slices.Contains(functions, fn.Name.Name) {
				continue
			}
			ast.Inspect(d, func(n ast.Node) bool {
				if id, ok := n.(*ast.Ident); ok && !names[id] && slices.Contains(functions, id.Name) {
					t.Errorf("%s calls %s: the database copy has no caller yet", files.Position(id.Pos()), id.Name)
				}
				return true
			})
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range functions {
		if !declared[name] {
			t.Errorf("not built: there is no function %s", name)
		}
	}
}
