import type { components } from "./schema";

export interface StartData {
  user: {
    id: number;
    username: string;
    display_name: string;
    role_name?: string;
  };
  authority: { is_administrator: boolean };
  /** Rows per page when the address names none: the setting base.list_page_size. */
  page_size: number;
  /** The most rows one export holds: the setting base.export_row_limit. */
  export_row_limit: number;
  navigation: components["schemas"]["Navigation"];
  csrf_token: string;
  /** Somebody answers `/api/v1/bus`, so a page can wait for changes. */
  live?: boolean;
  server_time: string;
  /** Unix seconds on the server's clock, except the two limits (decision 0123). */
  session: {
    idle_seconds: number;
    max_seconds: number;
    signed_in_at: number;
    last_activity: number;
    server_now: number;
  };
}

const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);

function validStartData(data: unknown): data is StartData {
  if (
    !record(data) ||
    !record(data.user) ||
    !record(data.authority) ||
    typeof data.user.id !== "number" ||
    !Number.isInteger(data.user.id) ||
    typeof data.user.username !== "string" ||
    typeof data.user.display_name !== "string" ||
    !record(data.navigation) ||
    data.navigation.version !== 2 ||
    typeof data.navigation.hash !== "string" ||
    !Array.isArray(data.navigation.apps) ||
    !data.navigation.apps.every(
      (app: unknown) =>
        record(app) &&
        typeof app.key === "string" &&
        typeof app.label === "string" &&
        Array.isArray(app.items) &&
        app.items.every(
          (item: unknown) =>
            record(item) &&
            typeof item.key === "string" &&
            typeof item.label === "string" &&
            typeof item.route === "string" &&
            item.route.startsWith("/") &&
            !item.route.startsWith("//") &&
            (item.section === undefined ||
              (record(item.section) &&
                typeof item.section.key === "string" &&
                typeof item.section.label === "string")) &&
            record(item.action) &&
            ["window", "client"].includes(String(item.action.type)) &&
            record(item.action.parameters) &&
            Object.values(item.action.parameters).every(
              (value) => typeof value === "string",
            ) &&
            (item.action.type === "client"
              ? typeof item.action.tag === "string"
              : typeof item.action.model === "string" &&
                Array.isArray(item.action.views)),
        ),
    ) ||
    typeof data.authority.is_administrator !== "boolean" ||
    typeof data.csrf_token !== "string" ||
    !data.csrf_token ||
    typeof data.server_time !== "string" ||
    !record(data.session) ||
    ![
      "idle_seconds",
      "max_seconds",
      "signed_in_at",
      "last_activity",
      "server_now",
    ].every((key) =>
      Number.isFinite((data.session as Record<string, unknown>)[key]),
    )
  )
    return false;
  return true;
}
export function parseStartData(element: HTMLElement | null): StartData {
  const data: unknown = JSON.parse(element?.textContent ?? "null");
  if (!validStartData(data))
    throw new Error("SHISO start data is missing or invalid.");
  return data;
}
