import { describe, expect, it } from "vitest";
import { registry } from "../../lib/registry";
import { clientActions } from "../actions/registry";
import { bulkActions } from "./Selection";
import { creators } from "./creators";
import { viewTypes } from "./CollectionView";
import { actions } from "./ActionButton";
import { fields, view_widgets, views } from "./Fields";

describe("registry categories", () => {
  it("hold the existing widgets and client actions, and nothing else yet", () => {
    expect(registry.category("fields")).toBe(fields);
    expect(registry.category("fields").get("status")).toBeDefined();
    expect(registry.category("view_widgets")).toBe(view_widgets);
    expect(registry.category("actions")).toBe(clientActions);
    expect(registry.category("actions").names()).toContain("security");
    expect(registry.category("systray").names()).toEqual([]);
    expect(registry.category("view_types")).toBe(viewTypes);
    expect(registry.category("views")).toBe(views);
    expect(registry.category("creators")).toBe(creators);
    expect(registry.category("bulk_actions")).toBe(bulkActions);
    expect(registry.category("button_actions")).toBe(actions);
  });
});
