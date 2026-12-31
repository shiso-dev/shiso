import { registry } from "../../lib/registry";
import type { ClientActionModule } from "../../lib/view-data";

export interface ClientActionProps {
  parameters: Record<string, string>;
}
/** A client page is registered by its module: the page (`default`) and, optionally, the reads
 * (`queries`) the route loader makes before the page replaces the screen being left. */
export const clientActions =
  registry.category<() => Promise<ClientActionModule>>("actions");
clientActions.add("attention", () => import("./Attention"));
clientActions.add("preferences", () => import("./Preferences"));
clientActions.add("security", () => import("./Security"));
clientActions.add("service_accounts", () => import("./ServiceAccounts"));
clientActions.add("settings_section", () => import("./SettingsPage"));
