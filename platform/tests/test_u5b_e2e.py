"""All registered surfaces inherit the same viewport, keyboard and axe gates."""

import base64
import functools
import gzip
import itertools
import json
import re
import threading
from datetime import timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
from playwright.sync_api import Page, expect

from base.accounts import services as accounts
from base.accounts.models import NavigationEntry, User
from base.mail_server.models import MailServer
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import make_admin
from base.tests.outbox_helpers import committed
from base.vault import services as vault
from base.view_engine.menu import declared_groups
from base.view_engine.registry import declarations
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host
from monitoring.tests.alerts_helpers import make_incident
from source.models import Branch, Commit, Repository

from .chatter_world import post
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import axe
from .test_web_e2e import page as page
from .ui_gates import FIRST_SCREEN_JS_MAX, ui_gate_failures
from .ui_select import choose, select_button  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / ".tmp/u5b"


def settled(page: Page) -> None:
    page.wait_for_function("""() => document.querySelector('main h1') &&
      ![...document.querySelectorAll('main [role=status], main h1')]
        .some(e => /Loading|Opening/.test(e.textContent)) &&
      !document.querySelector('main [aria-busy=true]')""")
    assert not {"Page not found", "Not found", "Not allowed", "This did not load"} & set(
        page.locator("main h1").all_text_contents()
    )
    expect(page.locator("main [role=alert]")).to_have_count(0)


def viewport_bounds(page: Page, width: int) -> None:
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.url
    outside = page.locator("body *").evaluate_all("""elements => elements.flatMap(e => {
      const s = getComputedStyle(e), r = e.getBoundingClientRect();
      if (!r.width || !r.height || s.visibility === 'hidden' || s.clipPath === 'inset(50%)' ||
          e.closest('[aria-hidden=true]') || (s.position === 'fixed' && r.bottom < 0)) return [];
      // A row that scrolls sideways inside its own box (tabs, a wide table) is allowed to hold
      // content past the edge: the box is what must fit the screen.
      for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) {
        const o = getComputedStyle(a).overflowX, b = a.getBoundingClientRect();
        const fits = b.left >= -1 && b.right <= innerWidth + 1;
        if (fits && ['auto', 'scroll'].includes(o)) return [];
      }
      return r.left < -1 || r.right > innerWidth + 1 ? [{tag:e.tagName,
        text:e.textContent.slice(0,60), left:r.left, right:r.right}] : [];
    })""")
    assert outside == [], (width, page.url, outside)


def test_the_viewport_gate_allows_a_row_that_scrolls_inside_itself_but_not_a_loose_overflow(
    page: Page,
):
    """Mutation proof for the scrolling-row exemption: the same wide row passes inside an
    overflow-x box that fits the screen, while an element past the edge outside one fails."""
    page.set_viewport_size({"width": 375, "height": 800})
    row = '<div style="display:flex;width:600px"><span style="flex:none">wide</span></div>'
    page.set_content(f'<div style="overflow-x:auto;max-width:100%">{row}</div>')
    viewport_bounds(page, 375)
    page.set_content('<div style="position:fixed;left:400px;top:0">loose</div>')
    with pytest.raises(AssertionError, match="loose"):
        viewport_bounds(page, 375)
    # overflow hidden or clip hides content the user can never reach: no exemption.
    for hidden in ("hidden", "clip"):
        page.set_content(f'<div style="overflow-x:{hidden};max-width:100%">{row}</div>')
        with pytest.raises(AssertionError, match="wide"):
            viewport_bounds(page, 375)


REPOSITORY_ADDRESS = "git@git.example.com:acme/addons.git"


def seed_alerting(env: Environment, incident: Any) -> None:
    """A row for each alerting list (channels, recipients, windows, deliveries)."""
    from monitoring.models import AlertRecipient, MaintenanceWindow
    from monitoring.tests.channel_helpers import mod

    AlertRecipient.objects.get_or_create(address="ops@example.com", environment=env)
    MaintenanceWindow.objects.get_or_create(
        environment=env,
        reason="Database upgrade",
        defaults={
            "starts_at": timezone.now(),
            "ends_at": timezone.now() + timedelta(hours=2),
        },
    )
    mod("dispatch").dispatch(incident, "opened")


def declared_routes(page: Page, live_server: Any) -> list[tuple[str, str]]:
    """Every declared list, form, card and workspace plus every client action and Settings."""
    # The Servers, Resources and Incidents declarations each need a row to open.
    seed_resource(make_host("alpha-host"), "beta-service")
    vault.store(None, "gate.token", "gate-value")  # the Secrets list needs a row to open
    env = Environment.objects.first()
    assert env
    incident = make_incident(environment=env)
    MailServer.objects.get_or_create(
        name="Company SMTP",
        defaults={"host": "smtp.example.com", "from_address": "ops@example.com"},
    )
    seed_alerting(env, incident)
    # The inbox needs a notification: a colleague mentions the administrators, one of whom looks.
    admins = [u.pk for u in User.objects.filter(grants__role__key="administrator")]
    colleague = make_admin("colleague")
    answer = post(colleague, env, "look", "note", mentions=admins)
    assert answer.status_code == 201, answer.content
    # The service accounts list and record need an account, its table of tokens a token.
    if not User.objects.filter(is_service_account=True).exists():
        account = accounts.create_service_account(colleague, colleague, "gate")
        accounts.issue_api_token(colleague, account)
    repository, _ = Repository.objects.get_or_create(
        project=env.project, address=REPOSITORY_ADDRESS
    )
    Branch.objects.get_or_create(repository=repository, name="main")
    Commit.objects.get_or_create(
        repository=repository, number="a" * 40, defaults={"committed_at": timezone.now()}
    )
    routes = []
    for declaration in declarations().values():
        response = page.request.get(live_server.url + declaration.endpoint).json()
        assert response["results"], declaration.model
        # the first row that can be edited, so the editing gates see a live form (the
        # Administrator role is read-only)
        rows = response["results"]
        pk = next(
            (r for r in rows if r.get("actions", {}).get("edit", {}).get("allowed", True)), rows[0]
        )["id"]
        routes.append((declaration.model + ":list", declaration.route + "?view=list"))
        if not declaration.list.route_field:  # else a row opens the record it is about
            routes.append((declaration.model + ":form", f"{declaration.route}/{pk}?view=form"))
        if declaration.card:
            routes.append((declaration.model + ":card", declaration.route + "?view=card"))
        if declaration.workspace:
            routes.append(
                (declaration.model + ":workspace", f"{declaration.route}/{pk}?view=workspace")
            )
    routes += [
        (item.tag, item.route) for group in declared_groups() for item in group.items if item.tag
    ]
    routes.append(("settings", "/access"))
    routes.append(("home", "/home"))
    # Every menu item has a page, whether or not the engine declares it.
    known = {route.split("?")[0] for _, route in routes}
    routes += [
        (item.key, item.route)
        for group in declared_groups()
        for item in group.items
        if item.route not in known
    ]
    return routes


def ui_gates(page: Page, name: str, route: str, width: int, failures: list[str]) -> None:
    """The owner-rule gates and the repeated-word gate for the page now showing."""
    headers = page.evaluate(HEADERS_JS)
    found = [f"words: {line}" for line in repeated_header_words(headers)]
    found += ui_gate_failures(page, route)
    failures += [f"{name} ({route}) at {width}: {line}" for line in dict.fromkeys(found)]


@pytest.mark.smoke
def test_every_declared_surface_in_both_themes(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    routes = declared_routes(page, live_server)
    sizes = {}
    scripts = set()
    weighed: dict[str, int] = {}  # each script's compressed size, fetched once
    failures: list[str] = []
    page.on(
        "request",
        lambda request: scripts.add(request.url) if request.resource_type == "script" else None,
    )
    # Every surface is walked in both themes (decision 0130); the administrator-only components
    # page is not in a menu, so it is added by hand.
    for name, route in [*routes, ("design.Components", "/design/components")]:
        scripts.clear()
        # 800 is the tablet width of the one column grid (decision 0137), walked in the light theme
        for scheme, width in [*itertools.product(("light", "dark"), (1280,)), ("light", 800)]:
            page.emulate_media(color_scheme=scheme)
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(live_server.url + route)
            settled(page)
            viewport_bounds(page, width)
            axe(page)
            label = f"{name} [{scheme}]"
            ui_gates(page, label, route, width, failures)
            edit = page.get_by_role("button", name="Edit", exact=True)
            if name.endswith(":form") and edit.count() == 1:
                # The inputs only exist while editing, so the input gates look there too.
                edit.click()
                page.locator("main article :is(input, textarea, select)").first.wait_for()
                ui_gates(page, label + " (editing)", route, width, failures)
            if name == "agents.Host:card":
                page.get_by_role("button", name="New", exact=True).click()
                page.get_by_role("dialog", name="Add server").wait_for()
                ui_gates(page, label + " (Add server dialog)", route, width, failures)
                page.keyboard.press("Escape")
        loaded = list(scripts)  # a late chunk may still arrive while this runs
        for url in loaded:
            if url not in weighed:
                body = page.request.get(url).body()
                weighed[url] = len(gzip.compress(body, compresslevel=6, mtime=0))
        sizes[name] = sum(weighed[url] for url in loaded)
        assert sizes[name] < FIRST_SCREEN_JS_MAX, (
            name,
            f"{sizes[name]} B of first-screen JavaScript, limit {FIRST_SCREEN_JS_MAX}, "
            f"{FIRST_SCREEN_JS_MAX - sizes[name]} B left",
        )
    assert failures == [], "\n".join(failures)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / "first-screen-js.json").write_text(json.dumps(sizes, indent=2))


HEADERS_JS = r"""() => {
  const shown = e => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.clipPath !== 'inset(50%)';
  };
  const text = e => e.textContent.trim().replace(/\s+/g, ' ');
  const main = document.querySelector('main');
  return {
    h1: [...main.querySelectorAll('h1')].filter(shown).map(text),
    // The breadcrumb's last item is the page itself, not another header.
    others: [
      ...[...main.querySelectorAll('nav[aria-label=Breadcrumb] ol a')]
        .map(e => ['breadcrumb', text(e)]),
      ...[...main.querySelectorAll('h2, h3, caption')].filter(shown)
        .map(e => [e.tagName.toLowerCase(), text(e)]),
      // A caption drawn as a plain label at the start of a card's toolbar row.
      ...[...main.querySelectorAll('[class*="_toolbar_"] > span')].filter(shown)
        .map(e => ['toolbar label', text(e)]),
    ],
  };
}"""
NOT_NAMING = {"needs", "your", "new", "details", "and", "the", "of"}


def header_words(text: str) -> set[str]:
    """Lower-cased significant words, without "needs", "your" or plural endings."""
    words = (
        word[:-1] if word.endswith("s") and len(word) > 3 else word
        for word in re.findall(r"[a-z0-9]+", text.lower())
    )
    return {word for word in words if word not in NOT_NAMING}


def repeated_header_words(headers: dict[str, Any]) -> list[str]:
    """The header elements that repeat a word naming the page (the h1's significant words)."""
    naming = set().union(*(header_words(text) for text in headers["h1"]))
    return [
        f"{kind} {text!r} repeats {sorted(naming & header_words(text))}"
        for kind, text in headers["others"]
        if naming & header_words(text)
    ]


def test_search_pins_preferences_and_workspace_keyboard(page, live_server, ui_world):
    user = ui_world["users"]["administrator"]
    authenticate(page, live_server, user)
    page.goto(live_server.url + "/attention")
    settled(page)
    page.keyboard.press("Control+p")
    search = page.get_by_role("combobox", name="Search projects, servers and everything else")
    expect(search).to_be_focused()
    search.fill("Acme")
    option = page.get_by_role("option", name=re.compile("Acme ERP"))
    expect(option.first).to_be_visible()
    assert page.get_by_role("option").first.inner_text().startswith("Acme ERP")
    page.get_by_role("button", name="Pin Acme ERP", exact=True).click()
    expect(page.get_by_role("button", name="Unpin Acme ERP", exact=True)).to_be_visible()
    # the pin shows at once (optimistic, U5r3a); the write follows
    for _ in range(50):
        if NavigationEntry.objects.filter(user=user, pinned=True).exists():
            break
        page.wait_for_timeout(100)
    assert NavigationEntry.objects.get(user=user, pinned=True).kind == "project"
    search.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Escape")
    expect(page.locator("header").get_by_role("button", name="Search")).to_be_focused()
    expect(page.get_by_role("listbox", name="Search results")).to_have_count(0)
    page.goto(live_server.url + "/preferences")
    settled(page)
    project = ui_world["prod"].project
    choose(page, "Start page", project.name)
    expect(page.get_by_role("status").filter(has_text="Preferences saved").first).to_be_visible()
    page.goto(live_server.url + "/")
    expect(page).to_have_url(re.compile(f"/projects/{project.pk}"))
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    settled(page)
    assert "child=" not in page.url  # the project form is shown until a child is chosen (0120)
    expect(page.get_by_role("heading", name="Acme ERP", exact=True)).to_be_visible()
    pane = page.get_by_role("complementary", name="Workspace items")
    pane.get_by_role("link", name="Staging 00", exact=True).click()
    expect(page.get_by_role("heading", name="Staging 00", exact=True)).to_be_visible()
    selected = page.url
    page.reload()
    settled(page)
    assert page.url == selected
    page.get_by_label("Filter environments").fill("no-such-name")
    expect(pane.get_by_text("No items match this filter.")).to_be_visible()
    page.get_by_label("Filter environments").fill("")
    summary = pane.locator("summary").first
    summary.click()
    assert not summary.locator("..").get_attribute("open")
    page.set_viewport_size({"width": 375, "height": 900})
    content = page.locator("article").first.bounding_box()
    assert content["y"] < pane.bounding_box()["y"]
    page.get_by_role("button", name="Projects: switch app", exact=True).click()
    expect(
        page.get_by_role("menu", name="Projects: switch app").get_by_role(
            "menuitem", name="Projects", exact=True
        )
    ).to_be_visible()
    viewport_bounds(page, 375)
    axe(page)


def test_workspace_cache_does_not_reuse_an_ordinary_first_page(page, live_server, ui_world):
    project = ui_world["prod"].project
    Environment.objects.bulk_create(
        [
            Environment(
                project=project, client=project.client, name=f"Extra {index}", kind="development"
            )
            for index in range(75)
        ]
    )
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/environments?project={project.pk}&page_size=100")
    expect(page.locator("tbody tr")).to_have_count(100)
    page.get_by_role("navigation", name="Main menu").get_by_role(
        "link", name="Projects", exact=True
    ).click()
    page.get_by_role("list", name="Projects", exact=True).get_by_role(
        "link", name=re.compile("Acme ERP")
    ).click()
    pane = page.get_by_role("complementary", name="Workspace items")
    expect(pane.locator("li")).to_have_count(104)
    page.get_by_label("Filter environments").fill("Extra 74")
    expect(pane.get_by_role("link", name="Extra 74", exact=True)).to_be_visible()


@pytest.mark.skipif(
    not (ROOT / "docs/design/prototype").exists(), reason="design mocks are not in this tree"
)
def test_screenshots_beside_reviewed_mock(page, live_server, ui_world):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    project = ui_world["prod"].project
    NavigationEntry.objects.create(
        user=ui_world["users"]["administrator"], kind="project", object_id=project.pk, pinned=True
    )
    examples = [
        ("attention", "/attention", "attention.html", ""),
        ("search-empty", "/attention", "attention.html", "empty"),
        ("search-typed", "/attention", "attention.html", "typed"),
        ("preferences", "/preferences", "preferences.html", ""),
        ("projects-cards", "/projects?view=card", "projects.html?view=cards", ""),
        ("projects-list", "/projects?view=list", "projects.html?view=list", ""),
        ("workspace", f"/projects/{project.pk}?view=workspace", "project.html", ""),
        ("more", "/attention", "attention.html", "more"),
    ]
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=str(ROOT))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for name, route, mock, state in examples:
            # only a phone has More (0126, 0127)
            for width in (375,) if state == "more" else (1280,):
                page.set_viewport_size({"width": width, "height": 900})
                page.goto(live_server.url + route)
                settled(page)
                if state in {"empty", "typed"}:
                    page.keyboard.press("Control+k")
                    if state == "typed":
                        page.locator("#global-search").fill("Acme")
                        expect(page.get_by_role("option").first).to_be_visible()
                    else:
                        expect(page.get_by_role("option").first).to_be_visible()
                elif state == "more":
                    page.get_by_role("button", name="More", exact=True).click()
                    expect(page.get_by_role("menu", name="More areas")).to_be_visible()
                viewport_bounds(page, width)
                actual = ARTIFACTS / f"{name}-{width}.png"
                page.screenshot(path=str(actual), full_page=True)
                page.goto(
                    f"http://127.0.0.1:{server.server_port}/docs/design/prototype/workspace/{mock}"
                )
                if state in {"empty", "typed"}:
                    page.locator("#go").focus()
                    if state == "typed":
                        page.locator("#go").fill("Acme")
                elif state == "more":
                    page.get_by_role("button", name="More", exact=True).click()
                page.evaluate("document.fonts.ready")
                prototype = ARTIFACTS / f"mock-{name}-{width}.png"
                page.screenshot(path=str(prototype), full_page=True)
                source = '<body style="margin:0;display:flex;align-items:flex-start">' + "".join(
                    f'<img style="width:{width}px" src="data:image/png;base64,'
                    f'{base64.b64encode(path.read_bytes()).decode()}">'
                    for path in (actual, prototype)
                )
                page.set_viewport_size({"width": width * 2, "height": 900})
                page.set_content(source)
                page.screenshot(path=str(ARTIFACTS / f"compare-{name}-{width}.png"), full_page=True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
