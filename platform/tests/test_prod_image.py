"""The production image (deploy/prod/Dockerfile): what can be read without building it. The built
image is checked on GitHub by scripts/acceptance/prod_image.sh (the CI job `stack`)."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from base.modules import changes
from base.view_engine import widgets
from fleet.agents import tools
from fleet.controllers.agent_views import DIST_FILES

REPO = Path(__file__).resolve().parents[2]
LET_IN = [
    "platform",
    "pyproject.toml",
    "LICENSE",
    "COPYING",
    "NOTICE",
    "uv.lock",
    "agent/release-key.pub",
    "docs/protocol/schemas",
    "web",
]


def read(path: str) -> str:
    return (REPO / path).read_text(encoding="utf-8")


def ignore_rules() -> list[str]:
    lines = (line.strip() for line in read(".dockerignore").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def in_build(path: str) -> bool:
    """Docker's own reading: the last rule that matches the path or a folder of it wins."""
    parts = path.split("/")
    result = True
    for rule in ignore_rules():
        pattern = re.escape(rule.removeprefix("!"))
        pattern = pattern.replace(r"\*\*/", "(.*/)?").replace(r"\*", "[^/]*")
        if any(re.fullmatch(pattern, "/".join(parts[: n + 1])) for n in range(len(parts))):
            result = rule.startswith("!")
    return result


def dockerfile() -> list[str]:
    """One instruction per item, continuation lines joined and comments left out."""
    lines = [
        line for line in read("deploy/prod/Dockerfile").splitlines() if not line.startswith("#")
    ]
    return [line for line in "\n".join(lines).replace("\\\n", " ").splitlines() if line.strip()]


def test_what_goes_into_the_build_is_a_list_of_what_may():
    rules = ignore_rules()
    assert rules[0] == "*"
    assert [r[1:] for r in rules if r.startswith("!")] == LET_IN


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".git/config",
        "platform/.env",
        "platform/base/.env.local",
        "web/.env.local",
        "web/.git/config",
        "platform/tests/settings.py",
        "platform/base/tests/test_health.py",
        "platform/conftest.py",
        "platform/base/__pycache__/x.pyc",
        "web/node_modules/vite/index.js",
        "platform/.mypy_cache/x.json",
        "platform/.ruff_cache/x",
        "platform/.pytest_cache/README.md",
        "platform/.import_linter_cache/x",
        "platform/.coverage",
        "platform/.coverage.host.123",
        "platform/htmlcov/index.html",
        "web/dist/index.html",
        "web/.shiso/assets.json",
        "agent/cmd/main.go",
        "deploy/dev/compose.yaml",
        "docs/development.md",
    ],
)
def test_it_stays_out_of_the_build(path):
    assert not in_build(path)


@pytest.mark.parametrize(
    "path",
    [
        "platform/manage.py",
        "platform/shiso/settings.py",
        "pyproject.toml",
        "uv.lock",
        "agent/release-key.pub",
        "docs/protocol/schemas/task-result.json",
        "web/package-lock.json",
        "web/src/main.tsx",
    ],
)
def test_it_goes_into_the_build(path):
    assert in_build(path)


def test_every_image_and_download_is_pinned():
    stages: set[str] = {"agent-dist"}  # the named build context of the agent's files
    for line in dockerfile():
        words = line.split()
        if words[0] == "FROM":
            image = words[1]
            # `node-${TARGETARCH}` picks one of the stages above
            own = image in stages or image == "node-${TARGETARCH}"
            assert own or "@sha256:" in image, line
            if "AS" in words:
                stages.add(words[-1])
        for source in re.findall(r"--from=(\S+)", line):
            assert source in stages or "@sha256:" in source, line
        if "http://" in line or "https://" in line:
            # downloads go through ADD, which checks the checksum; the one other address is the
            # apt source, signed by the key fetched that way
            assert (words[0] == "ADD" and words[1].startswith("--checksum=sha256:")) or (
                "signed-by=" in line
            ), line
        assert not re.search(r"\b(curl|wget|pip install)\b", line), line


def test_no_python_image_lacks_the_updates_of_3_12_16():
    """3.12.15 was 23 Debian security updates behind."""
    image = r"python:([0-9.]+)-slim-bookworm"
    places = {
        "deploy/prod/Dockerfile": image,
        ".devcontainer/Dockerfile": image,
        "scripts/acceptance/git_service/Dockerfile": image,
        ".github/workflows/ci.yml": image,
        "THIRD_PARTY.md": r"\| Python \(`python` image, slim-bookworm\) \| ([0-9.]+) ",
    }
    for path, pattern in places.items():
        found = re.findall(pattern, read(path))
        assert found and all(tuple(map(int, v.split("."))) >= (3, 12, 16) for v in found), path


def test_of_the_agents_folder_only_the_named_files_go_in():
    """The folder is its own build context, so .dockerignore does not apply to it."""
    named = set()
    for line in dockerfile():
        words = line.split()
        if words[:2] == ["COPY", "--from=agent-dist"]:
            named.update(words[2:-1])
    # The key is there only in a build with its own; written as a pattern it may be missing.
    # SHISO downloads and checks the other programs itself: the manifest only names them.
    assert named == {*DIST_FILES, "release-key.pu[b]"} - set(tools.files())


def test_no_program_keeps_a_set_user_or_set_group_bit():
    assert "-perm /6000 -exec chmod a-s {} +" in "\n".join(dockerfile())


def test_the_modes_of_a_checkout_do_not_make_the_code_writable():
    text = "\n".join(dockerfile())
    assert "find /opt ! -type l -perm /022 -exec chmod go-w {} +" in text
    assert "chmod 755 /var/tmp /run/lock" in text


def test_the_node_of_the_image_is_the_node_of_the_dev_container():
    dev = dict(re.findall(r"^ARG (NODE_\w+)=(\S+)", read(".devcontainer/Dockerfile"), re.M))
    text = "\n".join(dockerfile())
    for arch in ("amd64", "arm64"):
        assert dev[f"NODE_SHA256_{arch}"] in text
    assert f"v{dev['NODE_VERSION']}/" in text


def test_no_layer_is_given_a_secret_by_name():
    for line in dockerfile():
        if line.split()[0] in ("ENV", "ARG"):
            assert not re.search(r"KEY|PASSWORD|SECRET|TOKEN", line), line


def test_the_image_collects_the_static_files_and_takes_the_agents_files():
    text = "\n".join(dockerfile())
    assert "SHISO_STATIC_COLLECTED=1" in text
    assert "collectstatic --noinput" in text
    assert re.search(r"COPY --from=agent-dist .*manifest\.json\.sig", text)
    assert re.search(r"^USER 10001", text, re.M)


def settings_process(code: str, **env: str) -> subprocess.CompletedProcess[str]:
    """A fresh process with only what the Dockerfile's `collectstatic` step is given."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("SHISO_", "DJANGO_"))}
    key = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMD{}="
    needed = {
        "DJANGO_SETTINGS_MODULE": "shiso.settings",
        "SHISO_SECRET_KEY": "x" * 50,
        "SHISO_DB_HOST": "no-database.invalid",
        "SHISO_DB_NAME": "none",
        "SHISO_DB_USER": "none",
        "SHISO_DB_PASSWORD": "none",
        "SHISO_TEMPORAL_ADDRESS": "no-temporal.invalid:7233",
        "SHISO_MFA_ENCRYPTION_KEY": key.format("A"),
        "SHISO_VAULT_KEYS": key.format("E"),
        "SHISO_IDEMPOTENCY_KEYS": key.format("I"),
    }
    return subprocess.run(
        [sys.executable, *code.split()],
        cwd=REPO / "platform",
        env=clean | needed | env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_static_files_are_collected_without_database_or_temporal(tmp_path):
    done = settings_process(
        "manage.py collectstatic --noinput",
        SHISO_STATIC_COLLECTED="1",
        SHISO_STATIC_ROOT=str(tmp_path),
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert "accounts/auth.js" in (tmp_path / "staticfiles.json").read_text(encoding="utf-8")


def test_the_static_folder_can_be_named(tmp_path):
    show = "-c import django.conf as c;print(c.settings.STATIC_ROOT)"
    code = show.split(" ", 1)
    for env, want in ((str(tmp_path), tmp_path), ("", REPO / "dist" / "static")):
        done = subprocess.run(
            [sys.executable, *code],
            cwd=REPO / "platform",
            env=os.environ | {"DJANGO_SETTINGS_MODULE": "shiso.settings", "SHISO_STATIC_ROOT": env},
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.stdout.strip() == str(want), done.stderr[-2000:]


def test_the_browser_changes_of_a_bundle_elsewhere_are_read(tmp_path, settings):
    settings.SHISO_WEB_DIST = tmp_path
    (tmp_path / "browser-changes.json").write_text('{"example": {}}', encoding="utf-8")
    assert changes._built() == {"example": {}}


def test_the_widgets_of_a_bundle_elsewhere_are_read(tmp_path, settings):
    settings.SHISO_WEB_DIST = tmp_path
    (tmp_path / "widgets.json").write_text('{"fields": ["from_elsewhere"]}', encoding="utf-8")
    assert widgets.field_widgets() == {"from_elsewhere"}
    named = tmp_path / "named.json"
    named.write_text('{"fields": ["named"]}', encoding="utf-8")
    settings.SHISO_WIDGETS_FILE = named
    assert widgets.field_widgets() == {"named"}


def test_github_builds_and_tries_the_image():
    jobs = yaml.safe_load(read(".github/workflows/ci.yml"))["jobs"]
    runs = [step.get("run", "") for step in jobs["stack"]["steps"]]
    assert any("scripts/acceptance/prod_image.sh" in run for run in runs)
    assert "stack" in jobs["ci-passed"]["needs"]
