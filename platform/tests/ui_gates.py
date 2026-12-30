# ruff: noqa: E501  (the page scripts are one JavaScript line per statement)
"""Owner-rule UI gates (U5q), run by the every-surface walk on each page at 1280.

Each gate returns lines like "pattern: ..." so one walk reports every violation at once.
The page-level faults are the ones the owner kept finding by eye: a card inside a card or
dialog, "(required)" and "Choose an item" text, boxed or top-bordered inputs, unbuilt pages
in the menu, pages with neither a breadcrumb nor a lit top-menu item, a title that repeats the
current breadcrumb, a phone card row with a label and nothing beside it, a stale, offline or
unknown state drawn like a healthy one (A36), a browser-default button, text below 11px, a text
character standing in for an icon, a native select, and (button_state_failures, on the components
page) a focus ring that differs between button types. Decision 0144 removed the look-matching
gates (colours, geometry, grid, hover and disabled looks, tap size)."""

from typing import cast

from playwright.sync_api import Page

# Routes of menu items whose page is still the "not built yet" placeholder, and the packet that
# builds them. The walk fails when one stops being a placeholder (delete the entry) and when any
# other page is one (do not add entries without the owner).
UNBUILT: dict[str, str] = {}

# The JavaScript a page loads before it shows (gzip -6 bytes) stays under this limit (decision
# 0150: the largest measured first screen plus 20%).
FIRST_SCREEN_JS_MAX = 300_000  # owner, 16 November: largest 249,586 B (Environment form) + 20%

UI_GATES_JS = r"""() => {
  const fails = [];
  const shown = e => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' &&
      s.clipPath !== 'inset(50%)' && !e.closest('[aria-hidden=true]');
  };
  const name = e => e.tagName.toLowerCase() +
    (e.getAttribute('aria-label') ? `[${e.getAttribute('aria-label')}]` : '') +
    (typeof e.className === 'string' && e.className ? '.' + e.className.split(' ')[0] : '');
  const probe = document.createElement('div');
  probe.style.boxShadow = 'var(--shadow-card)';
  document.body.append(probe);
  const CARD = getComputedStyle(probe).boxShadow;
  probe.remove();
  const bordered = s => ['Top', 'Right', 'Bottom', 'Left']
    .every(k => parseFloat(s['border' + k + 'Width']) > 0 && s['border' + k + 'Style'] !== 'none');
  const INNER = 'button, input, select, textarea, summary, [role=combobox]';
  const CONTROL = INNER + ', a, [role=group]';
  // A card: the elevated surface, or a bordered box that holds other elements (a chip holds text).
  const cards = [...document.querySelectorAll('main *, [role=dialog], [role=dialog] *')]
    .filter(e => shown(e) && !e.matches(CONTROL)).filter(e => {
      const s = getComputedStyle(e);
      return s.boxShadow === CARD ||
        (bordered(s) && [...e.children].some(c => c.tagName !== 'svg') && !e.querySelector(INNER));
    });
  const surfaceOf = e => e.parentElement && e.parentElement.closest(
    cards.map((_, i) => `[data-gate-card="${i}"]`).join(',') || '[data-none]');
  cards.forEach((e, i) => e.setAttribute('data-gate-card', i));
  for (const e of cards) {
    // A dialog is itself a card, so anything drawn as a card inside it is nested.
    const outer = surfaceOf(e) || (e.parentElement && e.parentElement.closest('[role=dialog]'));
    if (outer) fails.push(`nested card: ${name(e)} inside ${name(outer)}`);
  }
  document.querySelectorAll('[data-gate-card]').forEach(e => e.removeAttribute('data-gate-card'));
  const visible = document.body.innerText;
  if (/\(required\)/i.test(visible)) fails.push('pattern: the text "(required)" is visible');
  const labels = [
    visible,
    ...[...document.querySelectorAll('option')].map(e => e.textContent),
    ...[...document.querySelectorAll('[placeholder], [aria-label]')]
      .map(e => (e.getAttribute('placeholder') || '') + ' ' + (e.getAttribute('aria-label') || '')),
  ];
  if (labels.some(text => /Choose an item/i.test(text)))
    fails.push('pattern: the text "Choose an item" is shown');
  const typed = e => !['checkbox', 'radio', 'hidden', 'file', 'button', 'submit'].includes(e.type);
  const fields = ':is(input, select, textarea)';
  for (const e of document.querySelectorAll(`main article ${fields}, [role=dialog] ${fields}`))
    if (shown(e) && typed(e) && parseFloat(getComputedStyle(e).borderTopWidth) > 0)
      fails.push(`pattern: ${name(e)} ${e.id || e.name} has a top border (a boxed input)`);
  for (const e of document.querySelectorAll('main select, [role=dialog] select'))
    if (shown(e) && bordered(getComputedStyle(e)))
      fails.push(`pattern: select ${e.id || e.name} is boxed, not underlined`);
  if (/This page is not built yet/.test(visible))
    fails.push('placeholder: the page is not built yet');
  const crumbs = document.querySelector('nav[aria-label=Breadcrumb]');
  // A menu that holds the page (More, the account menu) is lit on its trigger.
  const lit = [...document.querySelectorAll('header [aria-current]')].some(shown);
  // An open dialog hides the page behind it from assistive technology, so only the page is judged.
  // The home menu (/home) has no trail and no menus: its tiles are the way on.
  const home = location.pathname === '/home' &&
    document.querySelector('main nav[aria-label=Apps]');
  if (!document.querySelector('[role=dialog]') && !(crumbs && shown(crumbs)) && !lit && !home)
    fails.push('dead end: no breadcrumb and no top-menu item marked aria-current');
  // One title per page (owner rule): outside a record sheet (article) a heading is never the
  // text of the current crumb, which would name the page twice.
  const current = [...document.querySelectorAll('nav[aria-label=Breadcrumb] [aria-current=page]')]
    .filter(shown).map(e => e.textContent.trim().toLowerCase());
  for (const h of document.querySelectorAll('main h1'))
    if (shown(h) && !h.closest('article') && current.includes(h.textContent.trim().toLowerCase()))
      fails.push(`repeat: the title "${h.textContent.trim()}" repeats the current breadcrumb`);
  // A phone card never shows a label with nothing beside it (owner rule, decision 0128).
  for (const label of document.querySelectorAll('.phone-label')) {
    const cell = label.parentElement;
    if (shown(label) && !cell.textContent.replace(label.textContent, '').trim() &&
        !cell.querySelector('svg, img, input'))
      fails.push(`empty row: "${label.textContent}" is shown with nothing beside it`);
  }
  // A36: stale, offline and unknown are never the healthy colour, icon or dot.
  for (const e of document.querySelectorAll('[data-tone=success]'))
    if (shown(e) &&
        /out of date|offline|not checked yet|not known yet|unknown/i.test(e.textContent))
      fails.push(`A36: "${e.textContent.trim()}" is drawn in the healthy colour`);
  const look = e => {
    const c = getComputedStyle(e);
    return [c.backgroundColor, c.backgroundImage, c.boxShadow, c.outlineStyle].join('|');
  };
  const healthy = [...document.querySelectorAll('[data-status=fresh]')].filter(shown).map(look);
  const unhealthy = '[data-status=stale], [data-status=offline], [data-status=unknown]';
  for (const e of document.querySelectorAll(unhealthy))
    if (shown(e) && healthy.includes(look(e)))
      fails.push(`A36: a ${e.dataset.status} state looks like a healthy one`);
  // --- U5r1 (decision 0130): the bug families of direction B -----------------------------
  // react-aria's visually hidden dismiss buttons are neither drawn nor tapped
  const clipped = n => {
    for (; n; n = n.parentElement) {
      const s = getComputedStyle(n);
      if (s.clipPath === 'inset(50%)' || s.clip === 'rect(0px, 0px, 0px, 0px)') return true;
    }
    return false;
  };
  // No browser-default button anywhere (a grey bevel): every <button> is drawn by a shared rule.
  for (const e of document.querySelectorAll('button')) {
    if (!shown(e) || clipped(e)) continue;
    const s = getComputedStyle(e);
    if (s.borderTopStyle === 'outset' && parseFloat(s.borderTopWidth) > 0)
      fails.push(`default button: ${name(e)} "${e.textContent.trim().slice(0, 20)}" is unstyled`);
  }
  // Text is never below 11px, initials included.
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const e = n.parentElement;
    if (!n.textContent.trim() || !e || e.closest('script, style, noscript') || !shown(e)) continue;
    const size = parseFloat(getComputedStyle(e).fontSize);
    if (size < 11)
      fails.push(`text size: ${name(e)} "${n.textContent.trim().slice(0, 20)}" is ${size}px`);
  }
  // No text character stands in for an icon: an element whose whole text is one, or a
  // pseudo-element whose content is one.
  const GLYPH = /^[×✕✖✗✓✔›‹»«▾▴▲▼►◄←→↑↓↗↩⋮⋯…•●○+−]$/;
  for (const e of document.querySelectorAll('body *')) {
    if (!shown(e)) continue;
    if (!e.childElementCount && GLYPH.test(e.textContent.trim()))
      fails.push(`text icon: ${name(e)} is the character "${e.textContent.trim()}"`);
    for (const pseudo of ['::before', '::after']) {
      const content = getComputedStyle(e, pseudo).content;
      if (content && content !== 'none' && content !== 'normal' &&
          GLYPH.test(content.replace(/^["']|["']$/g, '')))
        fails.push(`text icon: ${name(e)}${pseudo} draws the character ${content}`);
    }
  }
  // No native select is shown: the shared Select draws every choice (decision 0130).
  for (const e of document.querySelectorAll('main select, [role=dialog] select'))
    if (shown(e)) fails.push(`native select: ${name(e)} ${e.id || e.name} is the browser's own`);
  return fails;
}"""


# A help window holds its whole text: scrolled to its start and end, the first and the last line are
# inside its box, and the box is on the screen.
HELP_BOX_JS = r"""tip => {
  const range = document.createRange();
  range.selectNodeContents(tip);
  const lines = () => [...range.getClientRects()].filter(r => r.width && r.height);
  const box = tip.getBoundingClientRect(), faults = [];
  const clip = ['auto', 'scroll'].includes(getComputedStyle(tip).overflowY);
  tip.scrollTop = 0;
  if (Math.min(...lines().map(r => r.top)) < box.top - 1) faults.push('text above its window');
  tip.scrollTop = tip.scrollHeight;
  const end = Math.max(...lines().map(r => r.bottom));
  if (end > box.bottom + 1)
    faults.push(`text ${Math.round(end - box.bottom)}px below its window`);
  if (!clip && tip.scrollHeight > tip.clientHeight + 1) faults.push('text outside its window');
  if (lines().some(r => r.left < box.left - 1 || r.right > box.right + 1))
    faults.push('text beside its window');
  if (box.top < 0 || box.left < 0 || box.bottom > innerHeight + 1 || box.right > innerWidth + 1)
    faults.push('window outside the screen');
  tip.scrollTop = 0;
  return faults;
}"""


NEXT_FRAME_JS = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"


def help_failures(page: Page) -> list[str]:
    """Each help icon of the page (of its dialog, while one is open), opened and measured. A help
    the test itself has open is measured and left as it is."""
    tip = page.get_by_role("tooltip")
    if tip.count():
        return [f"help: {line}" for line in tip.first.evaluate(HELP_BOX_JS)]
    dialog = page.locator("[role=dialog]:visible")
    scope = dialog.last if dialog.count() else page.locator("body")
    at = page.evaluate("() => [scrollX, scrollY]")
    failures: list[str] = []
    for icon in scope.locator("button[aria-label^='Help:']:visible").all():
        label = icon.get_attribute("aria-label")
        # a scroll closes the window: bring the icon into view and let its scroll event pass first
        icon.scroll_into_view_if_needed()
        page.evaluate(NEXT_FRAME_JS)
        icon.click()
        tip.wait_for()
        failures += [f"help: {label}: {line}" for line in tip.evaluate(HELP_BOX_JS)]
        page.keyboard.press("Escape")
        tip.wait_for(state="detached")
    page.mouse.move(0, 0)
    page.evaluate("([x, y]) => { document.activeElement.blur(); scrollTo(x, y); }", at)
    return failures


def ui_gate_failures(page: Page, route: str) -> list[str]:
    """Violations on the current page. Placeholders named in UNBUILT are expected, not failures."""
    # a focus line fading in is mid-colour; the gates judge the settled page
    page.evaluate(
        "() => Promise.all(document.getAnimations().filter(a => a instanceof CSSTransition)"
        ".map(a => a.finished.catch(() => 0)))"
    )
    failures = list(page.evaluate(UI_GATES_JS)) + help_failures(page)
    if route.split("?")[0] in UNBUILT:
        if not any(line.startswith("placeholder:") for line in failures):
            return [f"placeholder: {route} is built now; delete it from UNBUILT"]
        failures = [line for line in failures if not line.startswith("placeholder:")]
    return failures


def force(page: Page, selector: str, state: str | None) -> None:
    """Pin :hover, :focus or :focus-visible on every element that matches, as if the pointer or
    keyboard were there (two states with a space between, None releases it). Same effect as DevTools' "Force element state"."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("DOM.enable")
    cdp.send("CSS.enable")
    root = cdp.send("DOM.getDocument", {"depth": -1})["root"]["nodeId"]
    for node in cdp.send("DOM.querySelectorAll", {"nodeId": root, "selector": selector})["nodeIds"]:
        cdp.send(
            "CSS.forcePseudoState",
            {"nodeId": node, "forcedPseudoClasses": state.split() if state else []},
        )


BUTTON_STATES_JS = r"""() => {
  const p = document.createElement('i');
  p.style.cssText = 'box-shadow: 0 0 0 var(--ring-width) var(--ring)';
  document.body.append(p);
  const ring = getComputedStyle(p).boxShadow;
  p.remove();
  return { ring };
}"""

BUTTON_READ_JS = r"""selector => [...document.querySelectorAll(selector)].map(e => {
  const s = getComputedStyle(e);
  return { kind: e.dataset.kind, shadow: s.boxShadow };
})"""


SETTLE_JS = r"""selector => Promise.all([...document.querySelectorAll(selector)].flatMap(
  e => e.getAnimations().map(a => a.finished.catch(() => null))))"""


def button_state_failures(page: Page) -> list[str]:
    """Every button type draws its keyboard focus from the same rule (components page).

    Focus is the one halo; a break in one variant makes it differ from the others."""
    want = page.evaluate(BUTTON_STATES_JS)
    failures: list[str] = []
    selector = '[data-column="focus"] button'
    force(page, selector, "focus-visible")
    # a forced state starts a transition: read only once every transition has finished
    page.evaluate(SETTLE_JS, selector)
    for row in cast(list[dict[str, str]], page.evaluate(BUTTON_READ_JS, selector)):
        if row["shadow"] != want["ring"]:
            failures.append(f"focus: {row['kind']} ring is {row['shadow']}, not {want['ring']}")
    force(page, selector, None)
    return failures
