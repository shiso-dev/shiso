import { expect, it } from "vitest";
import { splitOnNames } from "./service-words";

it("cuts at whole names only", () => {
  const sentence =
    "odoo-prod.service did not restart. Restart again from prod.";
  expect(splitOnNames(sentence, ["prod", "odoo-prod.service"])).toEqual([
    "",
    "odoo-prod.service",
    " did not restart. Restart again from ",
    "prod",
    ".",
  ]);
  expect(splitOnNames("odoo-prod.service was not touched.", ["prod"])).toEqual([
    "odoo-prod.service was not touched.",
  ]);
});
