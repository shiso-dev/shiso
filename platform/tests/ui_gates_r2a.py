# ruff: noqa: E501  (the page scripts below are one JavaScript line per statement)
"""The U5r2a gate families, each a function of the page now showing that returns plain failure
lines. Every family exists because the walk found that kind of bug (docs/evidence/U5r2a.md)."""

from typing import cast

from playwright.sync_api import Page

# No list row repeats its status chip's words in another cell.
REPEAT_JS = r"""() => {
  const out = [];
  const shown = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const words = t => t.toLowerCase().match(/[a-z]{4,}/g) || [];
  for (const row of document.querySelectorAll('main tbody > tr, main [role=row]')) {
    const chip = row.querySelector('[class*="_status_"], [class*="_observed_"]');
    if (!chip || !shown(chip)) continue;
    const said = new Set(words(chip.textContent));
    if (!said.size) continue;
    const cells = [...row.children].filter(c => !c.contains(chip));
    for (const cell of cells) {
      const shared = words(cell.textContent).filter(w => said.has(w));
      if (shared.length) out.push(`repeat: "${chip.textContent.trim()}" chip and a cell "${cell.textContent.trim().slice(0, 50)}" share ${[...new Set(shared)]}`);
    }
  }
  return out;
}"""


# No help or hint text under a field that is neither focused nor in error or issue: hints live in
# the label's "?" tooltip and in the open picker, never as a permanent line.
HINT_JS = r"""() => {
  const out = [];
  const shown = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  for (const dd of document.querySelectorAll('main dd, [role=dialog] dd')) {
    if (dd.contains(document.activeElement)) continue;
    for (const p of dd.querySelectorAll('p, [class*="fieldHelp"]')) {
      if (!shown(p) || p.dataset.tone || p.closest('[role=listbox], [role=dialog] [role=dialog]')) continue;
      if (p.textContent.trim()) out.push(`hint: "${p.textContent.trim().slice(0, 50)}" shows under a field with no error`);
    }
  }
  return out;
}"""


# A short value (a kind, a status, a count) is never cut off with an ellipsis in a table cell.
TRUNCATED_JS = r"""() => {
  const out = [];
  if (innerWidth < 720) return out;
  for (const e of document.querySelectorAll('main td *, main td')) {
    if (!e.textContent.trim() || e.textContent.trim().length > 24) continue;
    if (getComputedStyle(e).textOverflow === 'ellipsis' && e.scrollWidth > e.clientWidth + 1)
      out.push(`truncated: "${e.textContent.trim()}" is cut off in its cell (${e.clientWidth}px for ${e.scrollWidth}px)`);
  }
  return out;
}"""


# A square icon button shows its glyph only: its name is for screen readers.
ICON_ONLY_JS = r"""() => {
  const out = [];
  for (const b of document.querySelectorAll('button[class*=iconButton], a[class*=iconButton]')) {
    if (!b.getBoundingClientRect().width || !b.querySelector('svg')) continue;
    const walker = document.createTreeWalker(b, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const t = n.textContent.trim();
      if (t && n.parentElement.getBoundingClientRect().width > 1.5 && getComputedStyle(n.parentElement).clipPath === 'none')
        out.push(`icon button: shows the text "${t}" beside its glyph`);
    }
  }
  return out;
}"""


# Every field label takes the text colour (owner, 9 November): optional ones are not muted.
LABEL_COLOUR_JS = r"""() => {
  const out = [];
  const probe = document.createElement('i');
  probe.style.color = 'var(--text)';
  document.body.append(probe);
  const text = getComputedStyle(probe).color;
  probe.remove();
  for (const dt of document.querySelectorAll('main dl[class*=kv] > dt, [role=dialog] dl[class*=kv] > dt')) {
    const label = dt.querySelector('label') || dt;
    if (!label.getBoundingClientRect().width) continue;
    const colour = getComputedStyle(label).color;
    if (colour !== text)
      out.push(`label colour: "${label.textContent.trim().slice(0, 20)}" is ${colour}, not the text colour ${text}`);
  }
  return out;
}"""


# U5r2b1 part 0: a status is never a bare dot or a colour alone. (An active router link carries data-status="active" too: not a status.)
STATUS_ICON_JS = r"""() => {
  const out = [];
  for (const e of document.querySelectorAll('main [data-status]:not(a)')) {
    if (e.closest('aside') || !e.getBoundingClientRect().width) continue;
    if (!e.querySelector('svg'))
      out.push(`status: "${e.textContent.trim() || e.getAttribute('data-status')}" has no icon (a dot or a colour alone)`);
  }
  return out;
}"""


def r2a_failures(page: Page) -> list[str]:
    found: list[str] = []
    for script in (
        REPEAT_JS,
        HINT_JS,
        TRUNCATED_JS,
        ICON_ONLY_JS,
        LABEL_COLOUR_JS,
        STATUS_ICON_JS,
    ):
        found += cast(list[str], page.evaluate(script))
    return list(dict.fromkeys(found))
