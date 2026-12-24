import type { ComponentType } from "react";
import { registry } from "../lib/registry";

/** What a module puts in the header: under the key of its menu, so it is drawn only where the
 * module is installed and the person may read what it shows. `href` is that menu's page. */
const systray = registry.category<ComponentType<{ href: string }>>("systray");

export function Systray({
  groups,
}: {
  groups: { key: string; items: { route: string }[] }[];
}) {
  return groups.map(({ key, items: [item] }) => {
    const Item = systray.get(key);
    return Item && <Item key={key} href={item.route} />;
  });
}
