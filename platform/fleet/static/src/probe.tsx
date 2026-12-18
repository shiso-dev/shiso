import { createElement } from "react";
import { registry } from "@/lib/registry";

/** P0 probe (move plan, risk R1): a browser file outside web/ that imports a package and web/src. */
export function Probe() {
  return createElement(
    "span",
    null,
    registry.category("fields").names().length,
  );
}
