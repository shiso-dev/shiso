"""`makemigrations` when a module extends another module's model with a stored field.

The add-ons live in a temporary folder and every command runs in a process of its own, because
Django apps cannot be added to a running one. `workshop` owns the model `Machine`; `repairs` (sorted
before it) and `yard` (sorted after it) each add a stored field, and `repairs` has a model too.
"""

import ast
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from django.apps import apps
from django.conf import settings
from django.db import models
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.questioner import MigrationQuestioner
from django.db.migrations.state import ModelState, ProjectState

from base.inheritance_migrations import AddExtensionColumn, ExtendingAutodetector

PLATFORM = Path(__file__).resolve().parents[2]
PASSWORD = os.environ.get("SHISO_MIGRATE_DB_PASSWORD", "")

MACHINE = """from django.db import models


class Labelled:
    def label(self):
        return self.name


class Machine(Labelled, models.Model):
    name = models.CharField(max_length=50)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)


class OldMachine(Machine):
    class Meta:
        proxy = True
"""
REPAIR = """from django.db import models


class Repair(models.Model):
    machine = models.ForeignKey("workshop.Machine", on_delete=models.CASCADE)
"""
PART = """

class Part(models.Model):
    repair = models.ForeignKey(Repair, on_delete=models.CASCADE)
"""
EXTENDS = """from django.db import models

from base.inheritance import Extends, computed


class MachineExtension(Extends):
    _inherit = "workshop.Machine"
"""
FIELD = """
    @computed(store=True, depends=("name",), field=models.{field})
    def compute_{name}(cls, records, request):
        return {{record.pk: 0 for record in records}}
"""
COUNT = "IntegerField(default=0)"

WORKSHOP_1 = """from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="Machine",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                )),
                ("name", models.CharField(max_length=50)),
            ],
        ),
        migrations.CreateModel(
            name="OldMachine",
            fields=[],
            options={"proxy": True, "indexes": [], "constraints": []},
            bases=("workshop.machine",),
        ),
    ]
"""
REPAIRS_1 = """import django.db.models.deletion
from django.db import migrations, models

from base.inheritance_migrations import AddExtensionColumn


class Migration(migrations.Migration):
    initial = True
    dependencies = [("workshop", "0001_initial")]
    operations = [
        migrations.CreateModel(
            name="Repair",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                )),
                ("machine", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, to="workshop.machine"
                )),
            ],
        ),
        AddExtensionColumn(
            model_label="workshop.machine",
            name="repair_count",
            field=models.IntegerField(default=0),
        ),
    ]
"""
YARD_1 = """from django.db import migrations, models

from base.inheritance_migrations import AddExtensionColumn


class Migration(migrations.Migration):
    dependencies = [("workshop", "0001_initial")]
    operations = [
        AddExtensionColumn(
            model_label="workshop.machine", name="yard_count", field=models.IntegerField(default=0)
        ),
    ]
"""
MIGRATE = """
import sys
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
for app, name in {steps!r}:
    MigrationExecutor(connection).migrate([(app, name)])
    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor)) - {{"django_migrations"}}
        columns = sorted(
            table.split("_")[0] + "." + column.name
            for table in tables
            for column in connection.introspection.get_table_description(cursor, table)
            if column.name not in ("id", "name", "machine_id")
        )
    print("STEP", app, name, sorted(tables), columns)
"""


def _fields(**fields: str) -> str:
    return EXTENDS + "".join(FIELD.format(name=n, field=f) for n, f in fields.items())


class Addons:
    def __init__(self, root: Path, database: str):
        self.root, self.database = root, database

    def write(self, name: str, *depends: str, **files: str) -> None:
        folder = self.root / name
        (folder / "migrations").mkdir(parents=True, exist_ok=True)
        (folder / "migrations" / "__init__.py").touch()
        (folder / "__init__.py").touch()
        manifest = {
            "name": name,
            "version": f"{settings.SHISO_SERIES}.1.0.0",
            "summary": f"{name} for tests",
            "author": "The SHISO Authors",
            "license": "LGPL-3.0-only",
            "depends": list(depends),
            "contract": 1,
            "data": [],
        }
        (folder / "__manifest__.py").write_text(repr(manifest))
        (folder / "apps.py").write_text(
            "from django.apps import AppConfig\n\n\n"
            f"class Config(AppConfig):\n    name = {name!r}\n"
            "    default_auto_field = 'django.db.models.BigAutoField'\n"
        )
        for file, text in files.items():
            (folder / f"{file}.py").write_text(text)

    def migration(self, app: str, name: str, text: str) -> None:
        (self.root / app / "migrations" / f"{name}.py").write_text(text)

    def migrations(self, app: str) -> dict[str, str]:
        files = sorted((self.root / app / "migrations").glob("0*.py"))
        return {f.stem: f.read_text() for f in files}

    def all_migrations(self) -> dict[str, dict[str, str]]:
        return {app: self.migrations(app) for app in ("workshop", "repairs", "yard")}

    def manage(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "manage.py", *args],
            cwd=PLATFORM,
            env={
                **os.environ,
                "DJANGO_SETTINGS_MODULE": "shiso.settings",
                "SHISO_DB_NAME": self.database,
                "SHISO_DB_USER": "shiso_migrate",
                "SHISO_DB_PASSWORD": PASSWORD,
                "SHISO_ADDONS_PATH": str(self.root),
                "SHISO_LOAD_ADDONS": "all",
                "PYTHONDONTWRITEBYTECODE": "1",  # a rewritten file of the same second is read again
            },
            capture_output=True,
            text=True,
            timeout=300,
        )

    def makemigrations(self) -> subprocess.CompletedProcess[str]:
        return self.manage("makemigrations", "--noinput", "workshop", "repairs", "yard")

    def migrate(self, *steps: tuple[str, str | None]) -> list[str]:
        """The tables and the added columns after each step (without `migrate`'s signals, which
        need SHISO's own tables)."""
        done = self.manage("shell", "-c", MIGRATE.format(steps=steps))
        assert done.returncode == 0, done.stdout + done.stderr
        return [line for line in done.stdout.splitlines() if line.startswith("STEP")]


def _admin() -> psycopg.Connection:
    return psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname="shiso_app",
        user="shiso_migrate",
        password=PASSWORD,
        autocommit=True,
    )


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    """An empty database of this file's own."""
    name = f"{os.environ['SHISO_DB_NAME']}_mig_{uuid.uuid4().hex[:8]}"
    with _admin() as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield name
        finally:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture(scope="module")
def new(tmp_path_factory: pytest.TempPathFactory, database: str) -> Addons:
    """No module has a migration yet; `makemigrations` writes them all in one run."""
    addons = Addons(tmp_path_factory.mktemp("new"), database)
    addons.write("workshop", models=MACHINE)
    addons.write("repairs", "workshop", models=REPAIR, extensions=_fields(repair_count=COUNT))
    addons.write("yard", "workshop", models="", extensions=_fields(yard_count=COUNT))
    done = addons.makemigrations()
    assert done.returncode == 0, done.stdout + done.stderr
    return addons


@pytest.fixture
def landed(tmp_path: Path, database: str) -> Addons:
    """Every module has its first migration, written by hand, and it matches the code."""
    addons = Addons(tmp_path, database)
    addons.write("workshop", models=MACHINE)
    addons.write("repairs", "workshop", models=REPAIR, extensions=_fields(repair_count=COUNT))
    addons.write("yard", "workshop", models="", extensions=_fields(yard_count=COUNT))
    addons.migration("workshop", "0001_initial", WORKSHOP_1)
    addons.migration("repairs", "0001_initial", REPAIRS_1)
    addons.migration("yard", "0001_yard_count", YARD_1)
    return addons


def _calls(text: str, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == name
    ]


def test_a_new_model_is_written_without_the_columns_of_the_modules_that_extend_it(new):
    owner = "".join(new.migrations("workshop").values())
    assert "name='Machine'" in owner
    assert "repair_count" not in owner and "yard_count" not in owner


def test_the_declaring_module_adds_its_column_after_the_migration_that_creates_the_model(new):
    for app, column in (("repairs", "repair_count"), ("yard", "yard_count")):
        having = [t for t in new.migrations(app).values() if _calls(t, "AddExtensionColumn")]
        assert len(having) == 1, new.migrations(app)
        (call,) = _calls(having[0], "AddExtensionColumn")
        values = {k.arg: ast.unparse(k.value) for k in call.keywords}
        assert values["model_label"] == "'workshop.machine'"
        assert values["name"] == f"'{column}'"
        assert "('workshop', '0001_initial')" in having[0]


def test_the_migration_names_no_extension_and_no_layer_but_keeps_real_bases(new):
    owner = "".join(new.migrations("workshop").values())
    assert "extensions" not in owner and "Own" not in owner
    bases = {
        ast.unparse(k.value)
        for call in _calls(owner, "CreateModel")
        for k in call.keywords
        if k.arg == "bases"
    }
    assert bases == {"(workshop.models.Labelled, models.Model)", "('workshop.machine',)"}


def test_nothing_is_left_to_do_after_makemigrations(new):
    done = new.manage("makemigrations", "--check", "--dry-run")
    assert done.returncode == 0, done.stdout + done.stderr


def test_new_modules_migrate_forward_and_back(new):
    last = {app: list(new.migrations(app))[-1] for app in ("repairs", "yard")}
    steps = new.migrate(
        ("repairs", last["repairs"]), ("yard", last["yard"]), ("yard", None), ("workshop", None)
    )
    both = "['repairs_repair', 'workshop_machine']"
    assert [s.split(" ", 3)[3] for s in steps] == [
        f"{both} ['workshop.repair_count']",
        f"{both} ['workshop.repair_count', 'workshop.yard_count']",
        f"{both} ['workshop.repair_count']",
        "[] []",
    ]


def test_a_column_and_a_new_model_in_one_run_form_one_chain(landed):
    landed.write(
        "workshop",
        models=MACHINE.replace(
            "(max_length=50)\n", "(max_length=50)\n    serial = models.IntegerField(default=0)\n"
        ),
    )
    landed.write(
        "repairs",
        "workshop",
        models=REPAIR + PART,
        extensions=_fields(repair_count=COUNT, part_count=COUNT),
    )
    landed.write(
        "yard", "workshop", models="", extensions=_fields(yard_count=COUNT, yard_place=COUNT)
    )
    done = landed.makemigrations()
    assert done.returncode == 0, done.stdout + done.stderr
    for app in ("repairs", "yard"):
        files = landed.migrations(app)
        for before, after in zip(list(files), list(files)[1:], strict=False):
            assert f"('{app}', '{before}')" in files[after]
        assert not any(name.endswith("_initial") for name in list(files)[1:])
    added = "".join(list(landed.migrations("repairs").values())[1:])
    assert "('workshop', '0002_machine_serial')" in added
    done = landed.manage("makemigrations", "--check", "--dry-run")  # two ends would stop it
    assert done.returncode == 0, done.stdout + done.stderr
    last = list(landed.migrations("repairs"))[-1]
    steps = landed.migrate(
        ("repairs", last), ("repairs", "0001_initial"), ("repairs", None), ("workshop", None)
    )
    assert "'repairs_part'" in steps[0] and "workshop.part_count" in steps[0]
    assert "'repairs_part'" not in steps[1] and "workshop.part_count" not in steps[1]
    assert "workshop.repair_count" in steps[1] and "workshop.repair_count" not in steps[2]


@pytest.mark.parametrize(
    "fields",
    [
        {"repair_count": "BigIntegerField(default=0)"},
        {"open_repairs": COUNT},
        {},
    ],
    ids=["changed", "renamed", "removed"],
)
def test_makemigrations_stops_when_a_stored_extension_field_changes(landed, fields):
    landed.write("repairs", "workshop", models=REPAIR + PART, extensions=_fields(**fields))
    before = landed.all_migrations()
    done = landed.makemigrations()
    assert done.returncode != 0, done.stdout
    assert "Traceback" not in done.stderr
    assert "workshop.machine.repair_count" in done.stderr
    assert "module repairs" in done.stderr and "by hand" in done.stderr
    assert landed.all_migrations() == before


def test_a_column_that_its_own_module_takes_over_stops_too(landed):
    landed.write("repairs", "workshop", models=REPAIR, extensions="")
    landed.write(
        "workshop",
        models=MACHINE.replace(
            "(max_length=50)\n",
            "(max_length=50)\n    repair_count = models.IntegerField(default=0)\n",
        ),
    )
    before = landed.all_migrations()
    done = landed.makemigrations()
    assert done.returncode != 0, done.stdout
    assert "module repairs" in done.stderr
    assert landed.all_migrations() == before


NOTE = """
from django.apps import apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.state import ProjectState
from base.view_engine.management.commands.migrate import Command
executor = MigrationExecutor(connection)
found = Command.autodetector(executor.loader.project_state(), ProjectState.from_apps(apps))
print("NOTE", sorted(found.changes(graph=executor.loader.graph)))
"""


def test_migrate_notes_the_change_and_does_not_fail(landed):
    landed.write("repairs", "workshop", models=REPAIR, extensions="")
    done = landed.manage("shell", "-c", NOTE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "NOTE ['repairs']" in done.stdout


def test_the_hand_written_migration_of_the_developer_guide_works_both_ways(landed):
    guide = (PLATFORM.parent / "docs" / "development.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)```", guide, re.DOTALL)
    (example,) = [block for block in blocks if "class RemoveExtensionColumn" in block]
    landed.write("repairs", "workshop", models=REPAIR, extensions=_fields(open_repairs=COUNT))
    landed.migration("repairs", "0002_open_repairs", example)
    done = landed.manage("makemigrations", "--check", "--dry-run")
    assert done.returncode == 0, done.stdout + done.stderr
    steps = landed.migrate(
        ("repairs", "0001_initial"),
        ("repairs", "0002_open_repairs"),
        ("repairs", "0001_initial"),
        ("workshop", None),
    )
    assert [s.split("] ")[1] for s in steps] == [
        "['workshop.repair_count']",
        "['workshop.open_repairs']",
        "['workshop.repair_count']",
        "[]",
    ]


def test_a_default_asked_for_once_does_not_stay_in_the_state():
    state = ProjectState()
    fields: list[tuple[str, Any]] = [("id", models.BigAutoField(primary_key=True))]
    state.add_model(ModelState("workshop", "Machine", fields))
    column = AddExtensionColumn(
        "workshop.machine", "place", models.IntegerField(default=7), preserve_default=False
    )
    assert column.deconstruct()[2]["preserve_default"] is False
    column.state_forwards("repairs", state)
    assert not state.models["workshop", "machine"].fields["place"].has_default()


class Yes(MigrationQuestioner):
    """Answers yes to `Was ... renamed to ...?`."""

    def ask_rename(self, *args: Any) -> bool:
        return True

    def ask_rename_model(self, *args: Any) -> bool:
        return True


@pytest.mark.parametrize(
    ("rename", "expected"),
    [
        (("rename_field", "agents", "host", "name", "title"), {"agents": ["RenameField"]}),
        (("rename_model", "agents", "Host", "Box"), {"agents": ["RenameModel"]}),
        (
            ("rename_field", "agents", "host", "sole_client", "one_client"),
            {"discovery": ["WriteByHand"]},
        ),
    ],
    ids=["a field of its own", "the extended model", "an extension field"],
)
def test_a_confirmed_rename_is_written_by_hand_only_for_an_extension_field(rename, expected):
    """`discovery` adds two columns to `agents.Host`; the migrations still say the old name."""
    loader = MigrationLoader(None)
    before = loader.project_state()
    getattr(before, rename[0])(*rename[1:])
    found = ExtendingAutodetector(before, ProjectState.from_apps(apps), Yes())
    changes = found.changes(graph=loader.graph)
    assert {
        app: [type(op).__name__ for m in migrations for op in m.operations]
        for app, migrations in changes.items()
    } == expected


def _reaches(text: str, module_of: dict[str, str]) -> set[str]:
    """The SHISO modules a migration file imports or depends on."""
    tree = ast.parse(text)
    names = {alias.name for n in ast.walk(tree) if isinstance(n, ast.Import) for alias in n.names}
    names |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    names = {name.split(".")[0] for name in names}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "dependencies":
            pairs = [n for n in ast.walk(node.value) if isinstance(n, ast.Tuple)]
            names |= {ast.literal_eval(pair.elts[0]) for pair in pairs}
    return {module_of[name] for name in names if name in module_of}


def _outside_depends(module: Any, files: list[Path]) -> list[str]:
    """`file: module` for each module a migration reaches without depending on it."""
    modules = settings.SHISO_MODULES
    labels = {config.name: config.label for config in apps.get_app_configs()}
    module_of = {m.name: m.name for m in modules}
    module_of |= {labels[app]: m.name for m in modules for app in m.apps}
    allowed = {module.name, *module.manifest["depends"]}
    return [
        f"{file.name}: {name}"
        for file in files
        for name in sorted(_reaches(file.read_text(encoding="utf-8"), module_of) - allowed)
    ]


def test_migrations_reach_only_what_their_module_depends_on():
    checked = 0
    for module in settings.SHISO_MODULES:
        folders = [
            Path(c.path) / "migrations" for c in apps.get_app_configs() if c.name in module.apps
        ]
        files = [file for folder in folders for file in sorted(folder.glob("0*.py"))]
        assert _outside_depends(module, files) == []
        checked += len(files)
    assert checked > 50  # it did look


def test_a_migration_that_reaches_a_module_above_it_is_found(tmp_path):
    planted = tmp_path / "0001_initial.py"
    planted.write_text(
        "import monitoring.extensions\nfrom fleet.agents import models\n\n\n"
        "class Migration:\n"
        '    dependencies = [("discovery", "0001_initial"), ("tenancy", "0001_initial")]\n'
    )
    base = next(m for m in settings.SHISO_MODULES if m.name == "base")
    assert _outside_depends(base, [planted]) == [
        "0001_initial.py: discovery",
        "0001_initial.py: fleet",
        "0001_initial.py: monitoring",
    ]
