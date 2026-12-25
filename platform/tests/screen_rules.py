# ruff: noqa: E501  (the page script is one JavaScript line per statement)
"""What every page must keep, measured in the browser: the owner's corrections that came more than
once. Each rule holds on any page, whatever its purpose, and takes its limit from a design token or
the column grid (web/src/tokens/tokens.css), never from a number written here.

`measure` returns findings as (rule, element, text). The rules:

width   A one-line field lies inside its field cell and is no wider than half of the grid of its
        form (--grid-half of --grid-columns). Long texts and tables of lines may take the whole row.
label   A label cell is --label-gap from its field cell and at most --label-max wide, and the values
        of one column of a form start at one place.
edge    On a list, the first and the last thing of the top of the page start and end where the table
        or the cards do; a record's sheet starts where the top starts. In a table the head of a
        column and its cells start at the same place, or end there for numbers.
slot    On a list: New, title, gear, then search, pages and views in this order, each level with its
        neighbours, the last one ending at the page's edge. On a record: the pages end at the edge.
fill    A table's columns reach the end of its card.
ground  The top of the page, the search and the content stand on the same ground.
line    Round a field or a button at most one line is drawn, no wider than its token, at rest, under the
        pointer and with the focus.
same    Edit leaves every label and value of a record where they were.
jump    Going from tab to tab, the top of the page and the tabs keep their place in every frame.
still   A page comes to rest.
mark    No second picture stands beside the SHISO logo, and none before the name of the app.
"""

from collections.abc import Callable
from dataclasses import dataclass

from playwright.sync_api import Page

from .ui_gates import force

Finding = tuple[str, str, str]


@dataclass(frozen=True)
class Known:
    """A fault that is on a page today, and why it still is. One that is gone fails the walk."""

    rule: str
    surface: str  # the surface's name, or "*" for a part that stands on every page
    element: str
    reason: str


# The page has its final shape: fonts are here, short changes have ended, and two frames in a row
# draw every box at the same place.
STILL_JS = r"""async () => {
  await document.fonts.ready;
  const frame = () => new Promise(done => requestAnimationFrame(done));
  // a turning icon is a picture, not a place
  const places = () => [...document.querySelectorAll('header *, main *, [role=dialog] *')].filter(e => !e.closest('svg'))
    .map(e => { const r = e.getBoundingClientRect(); return `${r.left},${r.top},${r.width},${r.height}`; }).join(';');
  for (let before = '', turn = 0; turn < 300; turn++) {
    await frame();
    const moving = document.getAnimations().some(a => a.playState === 'running' && a.effect?.getComputedTiming().endTime < 1500);
    const now = places();
    if (!moving && now === before) return true;
    before = now;
  }
  return false;
}"""

RULES_JS = r"""({ apps }) => {
  const out = [];
  const add = (rule, element, text) => out.push([rule, element, text]);
  const box = e => e.getBoundingClientRect();
  const shown = e => {
    const r = box(e), s = getComputedStyle(e);
    if (r.width <= 1 || r.height <= 1 || s.visibility === 'hidden') return false;
    for (let n = e; n; n = n.parentElement) {
      const c = getComputedStyle(n);
      if (c.clipPath === 'inset(50%)' || c.clip === 'rect(0px, 0px, 0px, 0px)') return false;
    }
    return true;
  };
  const all = (selector, root = document) => [...root.querySelectorAll(selector)].filter(shown);
  const words = e => e.textContent.trim().replace(/\s+/g, ' ').slice(0, 40);
  const near = (a, b) => Math.abs(a - b) <= 1;
  const px = Math.round;
  const token = value => {
    const ruler = document.createElement('i');
    document.body.append(ruler);
    ruler.style.setProperty('display', 'block');
    ruler.style.setProperty('position', 'absolute');
    ruler.style.setProperty('inline-size', value);
    const width = box(ruler).width;
    ruler.remove();
    return width;
  };
  const root = getComputedStyle(document.documentElement);
  const columns = Number(root.getPropertyValue('--grid-columns')), half = Number(root.getPropertyValue('--grid-half'));
  const labelGap = token('var(--label-gap)'), labelMax = token('var(--label-max)'), beside = token('var(--space-6)');
  // Where the eye sees something in a box: its texts, pictures, controls and tinted parts, cut to the box.
  const ink = (holder, limit = box(holder)) => {
    let left = Infinity, right = -Infinity;
    const take = r => {
      if (r.width <= 0.5 || r.height <= 1) return;
      left = Math.min(left, Math.max(r.left, limit.left)); right = Math.max(right, Math.min(r.right, limit.right));
    };
    const texts = document.createTreeWalker(holder, NodeFilter.SHOW_TEXT);
    for (let n = texts.nextNode(); n; n = texts.nextNode()) {
      if (!n.textContent.trim() || !shown(n.parentElement)) continue;
      const range = document.createRange();
      range.selectNodeContents(n);
      for (const r of range.getClientRects()) take(r);
    }
    for (const e of all('*', holder)) {
      const s = getComputedStyle(e);
      if (e.matches('svg, img, input, button') || s.backgroundColor !== 'rgba(0, 0, 0, 0)' || parseFloat(s.borderLeftWidth) > 0) take(box(e));
    }
    return left < right ? { left, right } : null;
  };

  // --- width and label ---------------------------------------------------------------------------
  const dialog = document.querySelector('[role=dialog]');
  const scope = dialog || document.querySelector('main');
  const LINE = ':is(input:not([type=checkbox], [type=radio], [type=hidden], [type=file]), select, button[aria-haspopup=listbox])';
  for (const e of all(`dd ${LINE}`, scope)) {
    if (e.closest('td, table')) continue;
    const cell = e.closest('dd'), row = cell.closest('dl'), r = box(e), c = box(cell);
    const name = words(cell.previousElementSibling || row).replace(/\s*\*$/, '');
    if (r.right > c.right + 1 || r.left < c.left - 1)
      add('width', name, `the field is ${px(r.width)}px in a cell of ${px(c.width)}px`);
    // a dialog, and a sheet as narrow as one beside a pane (56rem: the container query in
    // Views.module.css), stack their groups: one group is the whole row there
    const form = e.closest('[data-grid]') || e.closest('article') || scope;
    if (dialog || box(form).width <= token('56rem') || columns === half) continue;
    const s = getComputedStyle(form), inner = box(form).width - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);
    const most = inner * half / columns;
    if (r.width > most + 1) add('width', name, `the field is ${px(r.width)}px, more than ${half} of ${columns} columns (${px(most)}px)`);
  }
  for (const list of all('dl', scope)) {
    const starts = new Map();
    for (const dt of list.querySelectorAll(':scope > dt')) {
      const dd = dt.nextElementSibling;
      if (!dd || dd.tagName !== 'DD' || !shown(dt) || !shown(dd)) continue;
      const l = box(dt), f = box(dd), name = words(dt).replace(/\s*\*$/, '');
      if (f.top >= l.bottom) continue; // a phone puts the label over its field
      if (!near(f.left - l.right, labelGap)) add('label', name, `the field cell starts ${px(f.left - l.right)}px after the label cell, not ${px(labelGap)}px`);
      if (l.width > labelMax + 1) add('label', name, `the label cell is ${px(l.width)}px wide, more than ${px(labelMax)}px`);
      const column = [...starts.keys()].find(x => near(x, l.left));
      if (column === undefined) starts.set(l.left, f.left);
      else if (!near(starts.get(column), f.left)) add('label', name, `its value starts at ${px(f.left)}px, others of the column at ${px(starts.get(column))}px`);
    }
  }
  if (dialog) return out;

  // --- edge --------------------------------------------------------------------------------------
  const main = document.querySelector('main');
  const top = main.querySelector('[data-page-frame]');
  const bar = all('[aria-label="List search and pages"]', main)[0];
  const content = bar && [...all('table, [data-grid=cards]', main)].find(e => box(e).top >= box(bar).bottom - 1);
  if (top && content && !content.closest('article')) {
    const card = content.tagName === 'TABLE' ? content.parentElement : content, c = box(card);
    const first = ink(top), last = ink(bar);
    // a list of pages beside the content, as in Settings, is where the body of the page starts
    const side = all('[role=tablist][aria-orientation=vertical]', main)[0], start = side ? box(side).left : c.left;
    if (first && !near(first.left, start)) add('edge', 'top and content', `the top starts at ${px(first.left)}px, the content at ${px(start)}px`);
    if (last && !near(last.right, c.right)) add('edge', 'list bar and content', `the bar ends at ${px(last.right)}px, the content at ${px(c.right)}px`);
  }
  // the record's own card: the chatter beside it is a second one in the same article
  const clear = c => /^rgba\(.*, 0\)$/.test(c); // black, rgb(0, 0, 0), is a colour
  const sheet = all('article, article *', main).find(e => !clear(getComputedStyle(e).backgroundColor));
  if (top && sheet && shown(top)) {
    const t = box(top), s = box(sheet);
    if (!near(t.left, s.left)) add('edge', 'top and sheet', `the top starts at ${px(t.left)}px, the sheet at ${px(s.left)}px`);
    if (s.right > t.right + 1) add('edge', 'top and sheet', `the sheet ends at ${px(s.right)}px, after the top at ${px(t.right)}px`);
  }
  for (const table of all('table', main)) {
    const heads = [...(table.tHead?.rows[0]?.cells || [])];
    heads.forEach((head, index) => {
      const title = head.innerText.trim() && ink(head), number = head.hasAttribute('data-number');
      if (!title) return;
      for (const row of [...(table.tBodies[0]?.rows || [])].slice(0, 5)) {
        const cell = row.cells[index];
        if (row.cells.length !== heads.length || !cell || !shown(cell)) continue;
        const value = ink(cell);
        if (!value) continue;
        const side = number ? 'right' : 'left';
        if (near(title[side], value[side])) continue;
        const name = `${table.getAttribute('aria-label') || words(table.caption || table)}: ${head.innerText.trim()}`;
        add('edge', name, `the head ${number ? 'ends' : 'starts'} at ${px(title[side])}px, a cell at ${px(value[side])}px`);
        break;
      }
    });
  }

  // --- fill and ground ---------------------------------------------------------------------------
  for (const table of all('table', main)) {
    const frame = box(table.parentElement), t = box(table);
    const last = [...(table.tHead?.rows[0]?.cells || [])].filter(shown).at(-1);
    const name = table.getAttribute('aria-label') || words(table.caption || table);
    if (t.right < frame.right - 1) add('fill', name, `the table ends ${px(frame.right - t.right)}px before its card`);
    else if (last && box(last).right < t.right - 1) add('fill', name, `the columns end ${px(t.right - box(last).right)}px before the table`);
  }
  // what lies behind something: the first ground that reaches further than its card
  const ground = (e, card) => {
    for (; e; e = e.parentElement) {
      const c = getComputedStyle(e).backgroundColor;
      if (clear(c)) continue;
      if (card && box(e).width <= box(card).width + 1) continue;
      return c;
    }
    return 'none';
  };
  if (top && shown(top)) {
    const list = content && !content.closest('article') ? content.parentElement : null;
    const behind = [['the search and pages', bar && !bar.closest('article') ? ground(bar) : null], ['the content', list && ground(list, list)], ['the sheet', sheet && ground(sheet, sheet)]];
    for (const [name, colour] of behind)
      if (colour && colour !== ground(top)) add('ground', name, `stands on ${colour}, the top on ${ground(top)}`);
  }

  // --- slot --------------------------------------------------------------------------------------
  const middle = e => { const r = box(e); return r.top + r.height / 2; };
  const inOrder = (name, parts) => {
    const there = parts.filter(([, e]) => e && shown(e));
    for (let i = 1; i < there.length; i++) {
      const [a, one] = there[i - 1], [b, two] = there[i];
      if (box(two).left < box(one).right - 1) add('slot', name, `${b} is not after ${a}`);
      if (Math.abs(middle(one) - middle(two)) > 1.5) add('slot', name, `${b} is not level with ${a} (${px(middle(two) - middle(one))}px)`);
    }
  };
  if (bar && top) {
    const search = bar.querySelector('input[type=search]');
    const pages = [...bar.querySelectorAll('[role=group]')].find(g => /page/i.test(g.querySelector('button[aria-label^=Next]')?.getAttribute('aria-label') || ''));
    const views = bar.querySelector('[role=group][aria-label=View]');
    if (!search || !shown(search)) add('slot', 'search', 'the list has no search');
    if (!pages || !shown(pages)) add('slot', 'pages', 'the list has no page buttons');
    // filters in the search make it taller than one line: what follows is level with the first
    const picture = search && search.parentElement.querySelector(':scope > svg');
    const first = picture && middle(search) - middle(picture) > 1.5 ? picture : search;
    inOrder('list bar', [['search', first], ['the page buttons', pages], ['the view buttons', views]]);
    const title = top.querySelector('h1');
    if (title) {
      const gear = top.querySelector('#record-actions button'), create = top.querySelector('#record-buttons button, #record-buttons a');
      // a parent's small link above the title makes the title's own middle lower, so their stack counts
      let stack = title;
      for (let e = title.parentElement; e && e !== top; e = e.parentElement) if (e.querySelector(':scope > nav')) stack = e;
      inOrder('title row', [['New', create], ['the title', stack]]);
      // the gear may reach down for a finger: its picture is what one sees
      inOrder('title row', [['the title', title], ['the gear', gear && (gear.querySelector('svg') || gear)]]);
    }
  }
  const step = all('[role=group][aria-label="Records in this list"]', main)[0];
  if (step && top) {
    if (!top.contains(step)) add('slot', 'record pages', 'the page buttons stand outside the top');
    else if (!near(box(step).right, box(top).right)) add('slot', 'record pages', `the page buttons end at ${px(box(step).right)}px, the top at ${px(box(top).right)}px`);
  }

  // --- mark --------------------------------------------------------------------------------------
  const pictures = all('header svg, header img, .auth-brand svg, .auth-brand img').filter(e => !e.parentElement.closest('svg'));
  const isLogo = e => e.tagName === 'IMG' && /shiso/.test(e.getAttribute('src'));
  const gap = (a, b) => Math.max(a.left - b.right, b.left - a.right);
  // a picture that is a button counts with the button's own box: that is what stands beside the logo
  const body = e => box(e.closest('button, a') || e);
  for (const logo of pictures.filter(isLogo))
    for (const other of pictures) {
      const holder = other.closest('button, a');
      if (other === logo || Math.abs(middle(logo) - middle(other)) > box(logo).height) continue;
      const room = holder && holder === logo.closest('button, a') ? 0 : gap(body(logo), body(other));
      // the name of the app may carry its small arrow
      if (room < beside && !words(holder || other)) add('mark', 'logo', `another picture stands ${px(room)}px beside the logo`);
    }
  for (const e of all('header a, header button')) {
    if (e.closest('nav') || !apps.includes(e.innerText.trim())) continue;
    const name = ink(e), before = pictures.filter(p => !isLogo(p) && box(p).left < name.left + 1 && name.left - box(p).right < beside);
    if (before.length) add('mark', 'app name', `a picture stands before the name ${words(e)}`);
  }
  return out;
}"""


# The edges drawn round every field and button in one state: a border, an outline or a shadow ring
# (of the control itself or of the box drawn right round it). At most one on each side, no wider than
# its token (--line-width, or --ring-width for the focus); a field at rest has a border colour.
LINES_JS = r"""({ state }) => {
  const out = new Map();
  const box = e => e.getBoundingClientRect();
  const probe = document.createElement('i');
  document.body.append(probe);
  const value = (name, css) => { probe.style.setProperty(name, css); return getComputedStyle(probe)[name]; };
  const quiet = ['var(--border)', 'var(--border-strong)'].map(c => value('color', c));
  probe.style.setProperty('display', 'block'); probe.style.setProperty('position', 'absolute');
  const line = parseFloat(value('width', 'var(--line-width)')), ring = parseFloat(value('width', 'var(--ring-width)'));
  probe.remove();
  const seen = c => !/^rgba\(.*, 0\)$/.test(c) && c !== 'transparent';
  const drawn = e => {
    const s = getComputedStyle(e), edges = [];
    for (const side of ['Top', 'Right', 'Bottom', 'Left']) {
      const width = parseFloat(s[`border${side}Width`]);
      if (width > 0 && s[`border${side}Style`] !== 'none' && seen(s[`border${side}Color`])) edges.push([side, width, s[`border${side}Color`], 'border']);
    }
    const whole = (width, colour, kind) => { for (const side of ['Top', 'Right', 'Bottom', 'Left']) edges.push([side, width, colour, kind]); };
    if (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0 && seen(s.outlineColor)) whole(parseFloat(s.outlineWidth), s.outlineColor, 'outline');
    for (const [, colour, x, y, blur, spread] of s.boxShadow.matchAll(/(rgba?\([^)]*\)|color\([^)]*\)) (-?[\d.]+)px (-?[\d.]+)px (-?[\d.]+)px (-?[\d.]+)px/g))
      if (+x === 0 && +y === 0 && +blur === 0 && +spread > 0 && seen(colour)) whole(+spread, colour, 'ring');
    return edges;
  };
  const CONTROL = ':is(input:not([type=checkbox], [type=radio], [type=hidden], [type=file]), textarea, select, button, a[class*=button])';
  for (const e of document.querySelectorAll(`:is(main, [role=dialog]) ${CONTROL}`)) {
    const r = box(e);
    if (r.width <= 1 || getComputedStyle(e).visibility === 'hidden') continue;
    const edges = drawn(e);
    for (let n = e.parentElement, near = true; n && near && !n.matches('main, [role=dialog]'); n = n.parentElement) {
      const b = box(n);
      near = [r.left - b.left, r.top - b.top, b.right - r.right, b.bottom - r.bottom].every(d => d <= 2);
      if (near) edges.push(...drawn(n));
    }
    const field = !e.matches('button:not([aria-haspopup=listbox]), a');
    const name = `${field ? 'field' : 'button'} ${(e.getAttribute('aria-label') || e.labels?.[0]?.textContent || e.textContent).trim().slice(0, 30)}`;
    const say = text => out.set(name + text, ['line', name, `${state}: ${text}`]);
    for (const side of ['Top', 'Right', 'Bottom', 'Left']) {
      const here = edges.filter(edge => edge[0] === side);
      if (here.length > 1) say(`${here.length} lines on one side (${here.map(h => `${h[3]} ${h[1]}px`).join(', ')})`);
    }
    for (const [, width, colour, kind] of edges) {
      if (width > (state === 'focus' ? ring : line) + 0.1) say(`a ${kind} of ${width}px`);
      if (field && state !== 'focus' && !quiet.includes(colour)) say(`a ${kind} in ${colour}, which is no border colour`);
    }
  }
  return [...out.values()];
}"""

# react-aria marks the control the keyboard is on with an attribute of its own, next to the browser's state.
KEYBOARD_JS = r"""on => document.querySelectorAll(':is(main, [role=dialog]) button[data-rac]')
  .forEach(e => e.toggleAttribute('data-focus-visible', on))"""

# Where the sheet stands, and each label and its value from the start of the sheet, in reading order.
PLACES_JS = r"""() => {
  const sheet = document.querySelector('main article');
  if (!sheet) return [];
  const card = sheet.getBoundingClientRect(), start = card.left;
  const out = [['the sheet', Math.round(start), Math.round(card.top + scrollY)]];
  for (const dt of sheet.querySelectorAll('dl > dt')) {
    const dd = dt.nextElementSibling, l = dt.getBoundingClientRect();
    if (!l.width || dd?.tagName !== 'DD' || dt.closest('[role=tabpanel]')) continue;
    out.push([dt.textContent.trim().replace(/\s*\*$/, ''), Math.round(l.left - start), Math.round(dd.getBoundingClientRect().left - start)]);
  }
  return out;
}"""
Place = tuple[str, int, int]


def places(page: Page) -> list[Place]:
    return [(label, left, value) for label, left, value in page.evaluate(PLACES_JS)]


def moved(reading: list[Place], editing: list[Place]) -> list[Finding]:
    """Edit leaves the sheet and every label where they were while reading, in the same order (decision 0122)."""
    out: list[Finding] = []
    later = {label: (left, value) for label, left, value in editing}
    for label, left, value in reading:
        if label not in later:
            out.append(("same", label, "is there while reading and gone while editing"))
        elif max(abs(left - later[label][0]), abs(value - later[label][1])) > 1:
            out.append(
                ("same", label, f"{(left, value)} while reading, {later[label]} while editing")
            )
    names = [label for label, _, _ in reading if label in later]
    if names != [label for label, _, _ in editing if label in set(names)]:
        out.append(("same", "order of the fields", "differs between reading and editing"))
    return out


# Follows the top of the page and its tabs on every frame the browser draws, from now to `followed`.
FOLLOW_JS = r"""() => {
  const seen = window.screenRulesSeen = new Map();
  const look = () => {
    if (window.screenRulesSeen !== seen) return;
    const note = (name, e, aside = 0) => {
      const b = e.getBoundingClientRect();
      if (!b.width) return;
      seen.set(name, (seen.get(name) || new Set()).add(`${Math.round(b.left + aside)},${Math.round(b.top + scrollY)}`));
    };
    const top = document.querySelector('main [data-page-frame]');
    if (top) note('the top of the page', top);
    // a row of tabs too long for the page scrolls inside itself
    const bar = document.querySelector('main [role=tablist]');
    if (bar) for (const tab of bar.querySelectorAll('[role=tab]')) note(`the tab ${tab.textContent.trim()}`, tab, bar.scrollLeft);
    requestAnimationFrame(look);
  };
  look();
}"""
FOLLOWED_JS = r"""() => {
  const seen = window.screenRulesSeen;
  window.screenRulesSeen = null;
  return [...seen].filter(([, places]) => places.size > 1).map(([name, places]) => [name, [...places].join(' then ')]);
}"""


def jumps(page: Page, act: Callable[[], None]) -> list[Finding]:
    """What did not keep its place in any frame drawn while `act` ran and the page came to rest."""
    page.evaluate(FOLLOW_JS)
    act()
    assert page.evaluate(STILL_JS), f"{page.url} never stands still"
    return [("jump", name, text) for name, text in page.evaluate(FOLLOWED_JS)]


def lines(page: Page) -> list[Finding]:
    """Breaks of the one line round a control, at rest, under the pointer and with the focus."""
    out: list[Finding] = []
    controls = ":is(main, [role=dialog]) :is(input, textarea, select, button)"
    page.evaluate("() => document.activeElement?.blur()")  # Edit puts the focus in the first field
    for state in ("rest", "hover", "focus"):
        if state != "rest":
            force(page, controls, {"hover": "hover", "focus": "focus focus-visible"}[state])
        page.evaluate(KEYBOARD_JS, state == "focus")
        assert page.evaluate(STILL_JS), f"{page.url} never stands still"
        out += [
            (rule, element, text)
            for rule, element, text in page.evaluate(LINES_JS, {"state": state})
        ]
        if state != "rest":
            force(page, controls, None)
    return out


def measure(page: Page, apps: list[str]) -> list[Finding]:
    """Every break of the rules on the page as it stands now."""
    if not page.evaluate(STILL_JS):
        return [("still", "page", "it never stands still")]
    found = page.evaluate(RULES_JS, {"apps": apps})
    return [(rule, element, text) for rule, element, text in found]
