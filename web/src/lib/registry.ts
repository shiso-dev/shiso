export function createRegistry<T>() {
  const entries = new Map<string, T>();
  return {
    add(name: string, value: T) {
      if (entries.has(name))
        throw new Error(`Duplicate registry entry: ${name}`);
      entries.set(name, value);
    },
    get(name: string) {
      return entries.get(name);
    },
    names() {
      return [...entries.keys()];
    },
  };
}

/** Every lookup table of the browser (decision 0168): `registry.category("fields")` returns the
 * same registry every time, like Odoo's `registry.category`. A module extends `fields`,
 * `view_widgets`, `actions`, `systray` and `preferences`; the rest are the core's own lookups. */
export type Category =
  | "fields"
  | "view_widgets"
  | "actions"
  | "systray"
  | "preferences"
  | "view_types"
  | "views"
  | "creators"
  | "bulk_actions"
  | "button_actions"
  | "arrival_reads";
const categories = new Map<Category, ReturnType<typeof createRegistry>>();

export const registry = Object.assign(createRegistry, {
  category<T = unknown>(name: Category) {
    let found = categories.get(name);
    if (!found) categories.set(name, (found = createRegistry()));
    return found as ReturnType<typeof createRegistry<T>>;
  },
});
