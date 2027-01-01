package deploy

// Two databases with contents, dbcopy.py's own verbs, and a catalogue that is a Python dict: whatever ends a run,
// the good contents of each database stay. Root's part is played as it is: it marks a database that it sees back,
// and on the way back it drops only when each one is marked. Also what the body says and refuses.

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

const twoDatabases = `
import itertools, sys, types

source = open(sys.argv[1]).read().rstrip()
assert source.endswith("main()")
ns = {}
exec(compile(source[: -len("main()")], "dbcopy.py", "exec"), ns)


class PgError(Exception):
    pgcode = None

    class diag:
        message_primary = "server closed the connection unexpectedly"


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

# name -> (takes connections, connection limit, owner, contents)
there, end, count, said = {}, [None], [0], []


def statement(cursor, text, *names):
    count[0] += 1

    def ends(when):
        if end[0] and end[0][:2] == (when, count[0]):
            raise (Cut if end[0][2] == "cut" else PgError)

    ends("before")
    if text.startswith("DROP DATABASE"):
        del there[names[0]]
    elif "RENAME TO" in text:
        assert names[1] not in there, "renamed onto " + names[1]
        there[names[1]] = there.pop(names[0])
    else:
        there[names[0]] = (text.endswith("true"), *there[names[0]][1:])
    ends("after")


ns["statement"] = statement
ns["databases"] = lambda cursor: {name: found[:3] for name, found in there.items()}
ns["end_connections"] = lambda *args: None
ns["end_leftovers"] = lambda *args: None

DATABASES = [
    {"name": name, "copy": f"shiso-copy-e41-{i}", "old": f"shiso-old-e41-{i}"}
    for i, name in enumerate(("crm", "prod"))
]


def run(verb, marks, at=None):
    """-> the word, "done" or "cut" """
    end[0], count[0] = at, 0
    del said[:]
    order = [dict(d, **({"back": True} if m else {})) for d, m in zip(DATABASES, marks)]
    job = {"verb": verb, "databases": order, "minutes": 1, "program": "p", "role": "client",
           "socket": "/s", "address": "", "port": 5432}
    try:
        ns["run"](job, {}, said)
    except ns["Stop"] as stop:
        return stop.word
    except Cut:
        return "cut"
    return "done"


def start():
    there.clear()
    for d in DATABASES:
        there[d["name"]] = (True, -1, "client", "updated")
        there[d["copy"]] = (False, -1, "client", "good " + d["name"])


def check(what, got, want):
    if got != want:
        print(f"{what}: {got}, want {want}")


def put_back(marks, at, elsewhere, marks_are_lost):
    if not elsewhere:
        for d, m in zip(DATABASES, marks):
            if not m and d["copy"] not in there and d["old"] not in there:
                return "database_unclear", marks
    word = run("put_back", marks, at)
    new = list(marks)
    for i, d in enumerate(DATABASES):
        name = d["name"]
        back = name in there and there[name][0] and d["copy"] not in there
        back = back and (marks[i] or d["old"] in there)
        if elsewhere:
            back = word == "done"
        new[i] = new[i] or bool(back)
    return word, marks if marks_are_lost else new


def drop_on_the_way_back(marks, at, elsewhere):
    if not all(marks):
        return
    if not elsewhere:
        for d in DATABASES:
            if d["name"] not in there or not there[d["name"]][0]:
                return
    run("drop", marks, at)


def good(name):
    return any(found[3] == "good " + name for found in there.values())


ENDS = [None] + [
    (when, k, how) for how in ("cut", "error") for when in ("before", "after") for k in range(1, 9)
]
STEPS = [("put_back", at, lost) for at in ENDS for lost in (False, True)]
STEPS += [("drop", at, False) for at in ENDS]
for elsewhere in (False, True):
    for sequence in itertools.product(STEPS, repeat=2):
        start()
        marks = [False, False]
        for verb, at, lost in sequence:
            if verb == "put_back":
                marks = put_back(marks, at, elsewhere, lost)[1]
            else:
                drop_on_the_way_back(marks, at, elsewhere)
        if not (good("crm") and good("prod")):
            print(f"a good one is gone, elsewhere={elsewhere}: {sequence} {there}")
            sys.exit()
        for _ in range(2):
            word, marks = put_back(marks, None, elsewhere, False)
        right = all(there.get(n, ("",))[0] and there[n][3] == "good " + n for n in ("crm", "prod"))
        if word != "done" or not right:
            print(f"not healed, elsewhere={elsewhere}: {sequence} {word} {there}")
            sys.exit()

# A lost connection says nothing of the databases.
for when, k in itertools.product(("before", "after"), range(1, 7)):
    start()
    check(f"connection lost {when} {k}", run("put_back", [False, False], (when, k, "error")),
          "copy_failed")
    check(f"the next try after {when} {k}", run("put_back", [False, False]), "done")


def line(what, i=0):
    d = DATABASES[i]
    lines = [t for t in said if all(repr(n) in t for n in (d["name"], d["copy"], d["old"]))]
    if len(said) != 1 or len(lines) != 1:
        print(f"{what}: want one line with the three names: {said}")
        return
    for name in (d["name"], d["copy"], d["old"]):
        want = f"{name!r} not there"
        if name in there:
            state = "open" if there[name][0] else "closed"
            want = f"{name!r} {state}, owner {there[name][2]!r}"
        if want not in lines[0]:
            print(f"{what}: want {want}: {lines[0]}")


# What was found is said, for each way to "unclear".
for verb in ("put_back", "drop", "look"):
    start()
    del there["shiso-copy-e41-0"]
    if verb == "look":
        del there["shiso-copy-e41-1"]
    there["crm"] = (verb == "put_back", -1, "neighbour", "updated")
    check(f"{verb} of an unclear database", run(verb, [False, False]), "database_unclear")
    line(verb)
start()
there["shiso-old-e41-0"] = (False, -1, "client", "x")
there["crm"] = (True, -1, "client", "updated")
check("drop, an old one without its mark", run("drop", [False, False]), "database_unclear")
line("an old one without its mark")

# A database that cannot be dropped later is not copied.
for state in ((False, -1), (True, ns["BROKEN"])):
    there.clear()
    there["crm"] = (*state, "client", "x")
    there["prod"] = (True, -1, "client", "x")
    check(f"look at a database {state}", run("look", [False, False]), "database_unclear")


# PostgreSQL does not drop a template, so its copy is not equal to it.
def rows(cursor, query, *values):
    if "pg_stat_activity" in query or "aclexplode" in query or "pg_db_role_setting" in query:
        return []
    row = ["client", -1]
    if "d.datistemplate" in query:
        row.append(values[0] == "crm")
    return [tuple(row)]


ns["rows"], ns["statement"] = rows, lambda *args: None
cursor = types.SimpleNamespace(connection=types.SimpleNamespace(server_version=160000))
try:
    ns["copy_one"](cursor, 0, "crm", "shiso-copy-e41-0", "client", [])
    print("a template was copied as equal")
except ns["Stop"] as stop:
    check("a template", stop.word, "copy_not_equal")
`

func TestTheCopyBodyNeverLosesTheGoodDatabaseAndSaysWhatItFound(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3 here")
	}
	dir := t.TempDir()
	body, harness := filepath.Join(dir, "body"), filepath.Join(dir, "simulation.py")
	for path, text := range map[string]string{body: copyScript, harness: twoDatabases} {
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	out, err := exec.Command("python3", "-I", harness, body).CombinedOutput()
	if said := strings.TrimSpace(string(out)); err != nil || said != "" {
		t.Errorf("%v\n%s", err, said)
	}
}
