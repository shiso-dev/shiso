import { usePageLocation } from "./use-page-location";
import { useNavigate } from "@tanstack/react-router";
import type { RecordData, ViewAction } from "./view-types";
import { breadcrumbTrail } from "./navigation";

/** Opens the model's own form, empty and editable, at its `new` route (decision 0122). The
 * action's parameters preset fields in the address; names for presets travel in route state. */
export function useOpenCreate() {
  const navigate = useNavigate();
  const location = usePageLocation();
  return (
    action: Pick<ViewAction, "route" | "parameters">,
    parent: RecordData,
    extra: Record<string, string> = {},
  ) => {
    const search: Record<string, string> = {};
    const prefill: Record<string, unknown> = {};
    for (const [key, value] of Object.entries({
      ...action.parameters,
      ...extra,
    })) {
      search[key] = value.startsWith("$")
        ? String(parent[value.slice(1)])
        : value;
      if (value === "$id") prefill[`${key}_name`] = parent.name;
    }
    const query = new URLSearchParams(search).toString();
    void navigate({
      to: `${action.route}/new`,
      search: () => search,
      state: {
        navigationKind: "drill-in",
        pointer: false,
        prefill,
        breadcrumbs: breadcrumbTrail(location.state.breadcrumbs ?? [], {
          label: "New",
          href: `${action.route}/new${query && `?${query}`}`,
        }),
      },
    });
  };
}
