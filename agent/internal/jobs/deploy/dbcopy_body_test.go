package deploy

// dbcopy.py's own verbs, run against a catalogue that is a Python dict. No PostgreSQL: the statements are the three
// that change what is there, and a run can be ended before or after any one of them.

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

const simulation = `
import itertools, sys, types

source = open(sys.argv[1]).read().rstrip()
assert source.endswith("main()")
ns = {}
exec(compile(source[: -len("main()")], "dbcopy.py", "exec"), ns)


class PgError(Exception):
    pass


class Cut(BaseException):
    pass


class Cursor:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Connection:
    def cursor(self):
        return Cursor()

    def set_client_encoding(self, name):
        pass


psycopg2 = types.ModuleType("psycopg2")
psycopg2.Error = PgError
psycopg2.connect = lambda **kwargs: Connection()
sys.modules["psycopg2"] = psycopg2

NAME, COPY, OLD = "prod", "shiso-copy-e41-0", "shiso-old-e41-0"
BROKEN = ns["BROKEN"]
there, cut, count = {}, [None], [0]


def statement(cursor, text, *names):
    count[0] += 1
    if cut[0] == ("before", count[0]):
        raise Cut
    if text.startswith("DROP DATABASE"):
        del there[names[0]]
    elif "RENAME TO" in text:
        assert names[1] not in there, "renamed onto " + names[1]
        there[names[1]] = there.pop(names[0])
    else:
        there[names[0]] = (text.endswith("true"), *there[names[0]][1:])
    if cut[0] == ("after", count[0]):
        raise Cut


ns["statement"] = statement
ns["databases"] = lambda cursor: dict(there)
ns["end_connections"] = lambda *args: None
ns["end_leftovers"] = lambda *args: None


def run(verb, back, at=None):
    """-> the word, "done" or "cut" """
    cut[0], count[0] = at, 0
    order = [{"name": NAME, "copy": COPY, "old": OLD}]
    if back:
        order[0]["back"] = True
    job = {"verb": verb, "databases": order, "minutes": 1, "program": "p", "role": "client",
           "socket": "/s", "address": "", "port": 5432}
    try:
        ns["run"](job, {}, [])
    except ns["Stop"] as stop:
        return stop.word
    except Cut:
        return "cut"
    except KeyError as error:
        return "no verb " + str(error)
    return "done"


def state(has, limit=-1):
    there.clear()
    for name, present in zip((NAME, COPY, OLD), has):
        if present:
            there[name] = (name == NAME, limit if name == NAME else -1, "client")


def check(what, got, want):
    if got != want:
        print(f"{what}: {got}, want {want}")


STATES = list(itertools.product((False, True), repeat=3))
for has, back in itertools.product(STATES, (False, True)):
    name, copied, old = has
    state(has)
    before = dict(there)
    refused = not name or old and not back
    check(f"drop {has} back={back}", run("drop", back), "database_unclear" if refused else "done")
    check(f"drop {has} back={back} leaves", sorted(there), sorted(before) if refused else [NAME])

    state(has)
    word = run("put_back", back)
    exchanged = has in ((True, True, False), (False, True, True)) and not back
    good = exchanged or has == (True, False, True) or has == (True, False, False) and back
    check(f"put_back {has} back={back}", word, "done" if good else "database_unclear")
    if exchanged:
        check(f"put_back {has} leaves", sorted(there), [NAME, OLD])

    state(has)
    check(f"look {has}", run("look", back),
          "copy_in_the_way" if copied or old else "done" if name else "database_unclear")

for has in ((True, False, True), (True, False, False)):
    state(has, BROKEN)
    before = dict(there)
    check(f"drop, broken database {has}", run("drop", True), "database_unclear")
    check("it leaves", there, before)

state((True, True, True))
there[NAME] = (False, -1, "client")
check("drop, closed database", run("drop", True), "database_unclear")
check("it leaves", len(there), 3)

for target in (COPY, OLD):
    state((True, True, True))
    there[target] = (True, -1, "client")
    check(f"drop, {target} takes connections", run("drop", True), "not_dropped")
    check("it stays", sorted(there), sorted([NAME, target]))

# Whatever is put back and dropped, and wherever a run ends: one whole database stays.
POINTS = [None] + [(when, k) for when in ("before", "after") for k in range(1, 7)]
RUNS = list(itertools.product(("put_back", "drop"), POINTS))
for has, marked, broken in itertools.product(STATES, (False, True), (False, True)):
    state(has, BROKEN if broken else -1)
    start = dict(there)
    if not any(limit != BROKEN for _, limit, _ in start.values()):
        continue
    for sequence in itertools.product(RUNS, repeat=3):
        there.clear()
        there.update(start)
        back = marked
        for verb, at in sequence:
            word = run(verb, back, at)
            if not any(limit != BROKEN for _, limit, _ in there.values()):
                print(f"nothing whole left: {has} back={marked} broken={broken} {sequence}")
                sys.exit()
            # As root marks it.
            if verb == "put_back" and word == "done" and NAME in there and there[NAME][0] and COPY not in there and OLD in there:
                back = True
`

func TestTheCopyBodyDropsAndPutsBackByWhatIsThere(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3 here")
	}
	dir := t.TempDir()
	body, harness := filepath.Join(dir, "body"), filepath.Join(dir, "simulation.py")
	for path, text := range map[string]string{body: copyScript, harness: simulation} {
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	out, err := exec.Command("python3", "-I", harness, body).CombinedOutput()
	if said := strings.TrimSpace(string(out)); err != nil || said != "" {
		t.Errorf("%v\n%s", err, said)
	}
}
