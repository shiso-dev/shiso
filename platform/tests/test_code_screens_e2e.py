"""Branches, commits and the branch of an environment in the browser: from the repository to its
commits, and from an environment to the branch it follows and the commits of that branch."""

import hashlib
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from source.commit_problems import problem
from source.models import (
    Branch,
    BranchCommit,
    Commit,
    CommitModule,
    EnvironmentBranch,
    Repository,
)

from .screen_rules import measure
from .test_jitter_e2e import open_page
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import axe, no_overflow
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
WIDTHS = (1800, 1440, 1280, 375)
LONG = "Rework the invoice layout " + "so that every line of it fits on one page " * 4


@pytest.fixture
def code(ui_world) -> SimpleNamespace:
    """A repository that works, with the branches `main` (three commits) and `19.0-shop`."""
    repository = Repository.objects.create(
        project=ui_world["prod"].project, address="git@git.example.com:acme/erp.git",
        host="git.example.com", path="acme/erp", state="works",
        checked_at=timezone.now(), reached_at=timezone.now(), left_out=3,
    )  # fmt: skip
    branches = {}
    for name, titles in (
        ("main", ["Fix price list", LONG[:200], "Add VAT report"]),
        ("19.0-shop", ["Shop colours"]),
    ):
        commits = [
            Commit.objects.create(
                repository=repository,
                number=hashlib.sha1(title.encode()).hexdigest(),
                title=title,
                author="Ali",
                committed_at=timezone.now(),
            )
            for title in titles
        ]
        branches[name] = Branch.objects.create(
            repository=repository, name=name, commit=commits[-1].number
        )
        BranchCommit.objects.bulk_create(
            BranchCommit(branch=branches[name], commit=one) for one in commits
        )
    return SimpleNamespace(repository=repository, **{"main": branches["main"]})


def environment_url(ui_world) -> str:
    env = ui_world["prod"]
    return f"/projects/{env.project_id}?view=workspace&child={env.pk}#tab=code"


def commits_url(code) -> str:
    return rf"/commits\?repository={code.repository.pk}&branch={code.main.pk}$"


def fits(page) -> None:
    for width in WIDTHS:
        no_overflow(page, width)
    page.set_viewport_size({"width": 1280, "height": 900})


def test_from_a_repository_to_the_commits_of_a_branch(page, live_server, ui_world, code):
    EnvironmentBranch.objects.create(environment=ui_world["prod"], branch=code.main)
    open_page(page, live_server, ui_world, f"/repositories/{code.repository.pk}")
    main = page.locator("main")
    expect(main.get_by_text("Branches left out")).to_be_visible()
    row = main.get_by_role("row").filter(has_text="Add VAT report")
    expect(row.get_by_role("link", name=ui_world["prod"].name)).to_be_visible()
    expect(main.get_by_role("row")).to_have_count(3)  # the heads and two branches
    axe(page)
    fits(page)
    row.get_by_text("main", exact=True).click()
    expect(page).to_have_url(re.compile(commits_url(code)))
    settled(page)
    expect(page.locator("main h1")).to_have_text("Commits")
    expect(main.get_by_role("row")).to_have_count(4)
    expect(
        page.get_by_role("button", name=f"Remove filter: Repository: {code.repository.address}")
    ).to_be_visible()
    trail = page.get_by_role("navigation", name="Breadcrumb")
    expect(trail.get_by_role("link", name=code.repository.address)).to_be_visible()
    axe(page)
    fits(page)
    page.get_by_role("button", name="Remove filter: Branch: main").click()
    expect(main.get_by_role("row")).to_have_count(5)  # the commit of 19.0-shop too
    expect(page).to_have_url(re.compile(rf"/commits\?repository={code.repository.pk}$"))
    main.get_by_role("link", name=re.compile(" · Add VAT report$")).click()
    expect(page.locator("main h1")).to_have_text(re.compile(" · Add VAT report$"))
    expect(main.get_by_text(code.main.commit)).to_be_visible()
    fits(page)


def test_an_environment_gets_a_branch_and_shows_its_commits(page, live_server, ui_world, code):
    open_page(page, live_server, ui_world, "/attention")
    authenticate(page, live_server, ui_world["users"]["developer"])
    page.goto(live_server.url + environment_url(ui_world))
    settled(page)
    tab = page.get_by_role("tabpanel", name="Code")
    expect(tab.get_by_role("link", name=code.repository.address)).to_be_visible()
    expect(tab.get_by_text("No branch chosen yet")).to_be_visible()
    tab.get_by_role("button", name="Choose branch").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("combobox", name="Branch").fill("mai")
    page.get_by_role("option", name="main").click()
    axe(page)
    dialog.get_by_role("button", name="Choose", exact=True).click()
    expect(dialog).to_have_count(0)
    assert EnvironmentBranch.objects.get().branch == code.main
    expect(tab.get_by_role("link", name=re.compile(" · Add VAT report$"))).to_be_visible()
    fits(page)
    # react-aria speaks the chosen option through a nameless image and takes it away after 7 s
    expect(page.locator('[data-live-announcer] [role="img"]')).to_have_count(0, timeout=10_000)
    axe(page)
    tab.get_by_role("link", name="All 3").click()
    expect(page).to_have_url(re.compile(commits_url(code)))
    settled(page)
    expect(page.locator("main h1")).to_have_text("Commits")
    expect(page.locator("main").get_by_role("row")).to_have_count(4)
    page.go_back()
    tab.get_by_role("button", name="Choose branch").click()
    field = dialog.get_by_role("combobox", name="Branch")
    expect(field).to_be_focused()
    field.fill("99.0-gone")  # a name that fits a branch would be taken
    page.keyboard.press("Tab")
    expect(dialog.get_by_text("Choose one from the list.")).to_be_visible()
    expect(dialog.get_by_role("button", name="Choose", exact=True)).to_be_disabled()
    dialog.get_by_role("button", name="Cancel").click()
    assert EnvironmentBranch.objects.get().branch == code.main
    tab.get_by_role("button", name="Remove branch").click()
    dialog.get_by_role("button", name="Remove branch").click()
    expect(tab.get_by_text("No branch chosen yet")).to_be_visible()
    assert not EnvironmentBranch.objects.exists()


def test_the_code_tab_says_that_the_host_is_not_reached(page, live_server, ui_world, code):
    EnvironmentBranch.objects.create(environment=ui_world["prod"], branch=code.main)
    then = timezone.now() - timedelta(days=4, minutes=1)
    Repository.objects.update(state="unreachable", reached_at=then)
    open_page(page, live_server, ui_world, environment_url(ui_world))
    tab = page.get_by_role("tabpanel", name="Code")
    expect(tab.get_by_text("Git host not reachable")).to_be_visible()
    expect(tab.get_by_text("4 days ago")).to_be_visible()
    axe(page)
    fits(page)


def test_the_short_number_of_a_commit_is_whole_at_1280(page, live_server, ui_world, code):
    newest = code.main.commits.get(title=LONG[:200])
    Branch.objects.filter(pk=code.main.pk).update(commit=newest.number)
    open_page(page, live_server, ui_world, f"/repositories/{code.repository.pk}")
    page.set_viewport_size({"width": 1280, "height": 900})
    for path in (f"/repositories/{code.repository.pk}", f"/commits?branch={code.main.pk}"):
        page.goto(live_server.url + path)
        settled(page)
        cell = page.locator("main td").filter(has_text=newest.number[:7]).first
        whole = cell.evaluate(
            """(cell, number) => {
              const walk = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
              while (walk.nextNode()) {
                const at = walk.currentNode.data.indexOf(number);
                if (at < 0) continue;
                const range = document.createRange();
                range.setStart(walk.currentNode, at);
                range.setEnd(walk.currentNode, at + number.length);
                return range.getBoundingClientRect().right <= cell.getBoundingClientRect().right;
              }
            }""",
            newest.number[:7],
        )
        assert whole, path


def test_fetch_now_brings_a_new_branch_without_a_reload(page, live_server, ui_world, code):
    """The worker does not run here: the test does its part."""
    open_page(page, live_server, ui_world, f"/repositories/{code.repository.pk}")
    button = page.get_by_role("button", name="Fetch now", exact=True)
    button.click()
    expect(page.get_by_role("status").get_by_text("Fetch started.")).to_be_visible()
    expect(button).to_have_attribute("aria-disabled", "true")
    Branch.objects.create(repository=code.repository, name="hotfix", commit=code.main.commit)
    assert Operation.objects.filter(action_type="source.repository.fetch").update(state="succeeded")
    expect(button).to_have_attribute("aria-disabled", "false", timeout=15_000)
    expect(page.locator("main").get_by_role("link", name="hotfix")).to_be_visible()


def test_a_consultant_reads_the_code_and_chooses_nothing(page, live_server, ui_world, code):
    EnvironmentBranch.objects.create(environment=ui_world["prod"], branch=code.main)
    open_page(page, live_server, ui_world, "/attention")
    authenticate(page, live_server, ui_world["users"]["functional_consultant"])
    page.goto(live_server.url + environment_url(ui_world))
    settled(page)
    tab = page.get_by_role("tabpanel", name="Code")
    expect(tab.get_by_text("main", exact=True)).to_be_visible()
    expect(tab.get_by_role("button", name="Choose branch")).to_have_count(0)
    page.goto(f"{live_server.url}/repositories/{code.repository.pk}")
    settled(page)
    for name in ("Verify", "Fetch now"):
        expect(page.get_by_role("button", name=name)).to_have_count(0)


def test_without_a_branch_or_repository_the_tab_says_what_to_do(page, live_server, ui_world, code):
    open_page(page, live_server, ui_world, "/environments/new")
    expect(page.get_by_role("button", name="Save changes")).to_be_visible()
    expect(page.get_by_role("tab", name="Code")).to_have_count(0)
    Branch.objects.all().delete()
    page.goto(live_server.url + environment_url(ui_world))
    tab = page.get_by_role("tabpanel", name="Code")
    expect(tab.get_by_text("No branches yet: fetch the repository first.")).to_be_visible()
    Repository.objects.all().delete()
    page.reload()
    expect(tab.get_by_text("No main repository yet.")).to_be_visible()
    axe(page)
    fits(page)
    tab.get_by_role("button", name="Add repository").click()
    expect(page).to_have_url(
        re.compile(rf"/repositories/new\?project={ui_world['prod'].project_id}$")
    )


def read_commit(code) -> Commit:
    """The newest commit of `main`, as SHISO has read it: modules, a submodule, problems."""
    commit = Commit.objects.get(number=code.main.commit)
    place = {"host": "github.com", "place": "OCA/server-tools", "commit": "a" * 40}
    commit.submodules = [{"path": "oca/server-tools", "found": None, **place}]
    line = {"condition": "", "marks": [], "file": "requirements.txt"}
    commit.requirements = [
        {"line": 1, "name": "phonenumbers", "rule": "==8.13.1", **line},
        {"line": 2, "name": "xlrd", "rule": "", **line},
    ]
    commit.state = "waiting"
    commit.save()
    for position, (folder, python) in enumerate(
        (("addons/acme_sale", ["phonenumbers"]), ("addons/acme_stock", []), ("oca/acme_sale", []))
    ):
        name = folder.rpartition("/")[2]
        CommitModule.objects.create(
            commit=commit, folder=folder, name=name, position=position, hidden=position == 2,
            manifest="__manifest__.py", version="18.0.1.0.0", licence="LGPL-3", python=python,
        )  # fmt: skip
    for row in (
        problem("lfs", "addons/acme_sale/static/logo.png"),
        problem("line_unpinned", "requirements.txt, line 2", package="xlrd"),
        problem("hidden", "oca/acme_sale", name="acme_sale", first="addons/acme_sale"),
    ):
        row.commit = commit
        row.save()
    return commit


def test_a_commit_shows_what_it_holds_and_what_stops_a_deploy(page, live_server, ui_world, code):
    commit = read_commit(code)
    open_page(page, live_server, ui_world, f"/commits/{commit.pk}")
    main = page.locator("main")
    expect(main.get_by_text("Waiting for a submodule").first).to_be_visible()
    for tab, rows, words in (
        ("Modules", 3, "Not loaded: another copy comes first"),
        ("Python packages", 2, "requirements.txt, acme_sale"),
        ("Submodules", 1, "github.com/OCA/server-tools"),
        ("Problems", 4, "github.com/OCA/server-tools is no repository of this project."),
    ):
        page.get_by_role("tab", name=tab, exact=True).click()
        panel = page.get_by_role("tabpanel", name=tab, exact=True)
        expect(panel.get_by_role("row")).to_have_count(rows + 1)
        expect(panel.get_by_text(words)).to_be_visible()
        settled(page)
        axe(page)
        for width in WIDTHS[:3]:
            page.set_viewport_size({"width": width, "height": 900})
            settled(page)
            assert measure(page, []) == []
        fits(page)
    first = page.get_by_role("tabpanel", name="Problems").get_by_role("row").nth(1)
    expect(first).to_contain_text("Stops a deploy")


def test_an_unread_commit_says_so_and_shows_what_was_found_without_a_reload(
    page, live_server, ui_world, code
):
    commit = Commit.objects.get(number=code.main.commit)
    open_page(page, live_server, ui_world, f"/commits/{commit.pk}")
    expect(page.locator("main").get_by_text("SHISO is reading this commit.")).to_be_visible()
    commit.refresh_from_db()
    assert commit.state == "reading"
    commit.state = "ready"
    commit.save()
    expect(page.locator("main").get_by_text("No Odoo module")).to_be_visible(timeout=30_000)
    expect(page.get_by_role("tab", name="Submodules")).to_have_count(0)


def test_the_list_finds_the_commits_with_problems(page, live_server, ui_world, code):
    commit = read_commit(code)
    Commit.objects.filter(pk=commit.pk).update(state="problems")
    open_page(page, live_server, ui_world, "/commits?state=problems")
    expect(page.locator("main").get_by_role("row")).to_have_count(2)
    expect(page.locator("main").get_by_text("Has problems").first).to_be_visible()
    axe(page)
    fits(page)
