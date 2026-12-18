// The names of the field and view widgets in source text, for dist/widgets.json (decision 0168).
// shortcut: reads `fields.add("name"` and `registry.category("fields").add("name"` with a string
// literal; a name built at run time is missed. Upgrade to loading the registries if that bites.
const CATEGORIES = ["fields", "view_widgets"];

export function findWidgets(sources) {
  const found = Object.fromEntries(CATEGORIES.map((c) => [c, new Set()]));
  for (const text of sources)
    for (const c of CATEGORIES)
      for (const m of text.matchAll(
        new RegExp(
          `(?:\\b${c}|category\\("${c}"\\))\\.add\\(\\s*"([^"]+)"`,
          "g",
        ),
      ))
        found[c].add(m[1]);
  return Object.fromEntries(CATEGORIES.map((c) => [c, [...found[c]].sort()]));
}

// The icon names the web build draws: the keys of `ICONS` in source text, for the `icons` list of
// dist/widgets.json (menu `web_icon` is checked against it).
export function findIcons(sources) {
  const names = new Set();
  for (const text of sources) {
    const block = text.split(/const ICONS\b[^{]*=\s*\{/)[1]?.split(/^\};/m)[0];
    for (const m of block?.matchAll(/^\s+"?([a-z0-9-]+)"?:/gm) ?? [])
      names.add(m[1]);
  }
  return [...names].sort();
}

// What the build writes to dist/widgets.json.
export const scan = (sources) => ({
  ...findWidgets(sources),
  icons: findIcons(sources),
});

// The `patch(Target, ...)` calls in source text, as the target's name: `FormView.prototype` is
// `FormView`; a target that is not a plain name (a call, an index) is null. Same literal scan.
export function findPatches(sources) {
  const found = [];
  for (const text of sources)
    for (const m of text.matchAll(
      /(?<![\w$.])patch\(\s*(?:([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*[,)])?/g,
    ))
      found.push(m[1]?.replace(/\.prototype$/, "") ?? null);
  return found;
}

// What each module's files add to every registry and patch, for dist/browser-changes.json (the
// Modules screen). `registry.category("x").add("name"` in any category, plus the `fields` and
// `view_widgets` scan above; a bare `actions.add(` is not read, only the category form.
export function browserChanges(sourcesByModule) {
  return Object.fromEntries(
    Object.entries(sourcesByModule).map(([module, sources]) => {
      const registrations = findWidgets(sources);
      for (const text of sources)
        for (const m of text.matchAll(
          /category\("([^"]+)"\)\.add\(\s*"([^"]+)"/g,
        ))
          registrations[m[1]] = [
            ...new Set([...(registrations[m[1]] ?? []), m[2]]),
          ].sort();
      return [module, { registrations, patches: findPatches(sources) }];
    }),
  );
}
