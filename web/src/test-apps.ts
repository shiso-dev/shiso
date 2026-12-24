// The menu of the app switcher's tests: three apps, a heading, and the two groups that are no app.
import { startData } from "./test-data";

const entry = (
  key: string,
  label: string,
  route: string,
  extra: Record<string, unknown> = {},
) => ({
  key,
  label,
  route,
  action: {
    type: "window" as const,
    model: `m.${key}`,
    views: ["list", "form"],
    parameters: {},
  },
  ...extra,
});
const client = (key: string, label: string, route: string) => ({
  key,
  label,
  route,
  action: { type: "client" as const, tag: key, parameters: {} },
});
const servers = { section: { key: "servers", label: "Servers" } };

export const fleet = {
  key: "fleet",
  label: "Fleet",
  icon: "server",
  items: [
    entry("projects", "Projects", "/projects"),
    entry("clients", "Clients", "/clients"),
    entry("hosts", "Servers", "/hosts", servers),
    entry("discovery", "Discovery", "/discovery", servers),
    entry("operations", "Operations", "/operations"),
  ],
};
export const monitoring = {
  key: "monitoring",
  label: "Monitoring",
  items: [entry("incidents", "Incidents", "/incidents")],
};
export const settings = {
  key: "base.menu_settings",
  label: "Settings",
  icon: "settings",
  items: [entry("roles", "Roles", "/roles")],
};
export const attention = {
  key: "attention",
  label: "Attention",
  items: [client("attention", "Attention", "/attention")],
};
export const account = {
  key: "account",
  label: "Account",
  items: [client("preferences", "Preferences", "/preferences")],
};

export const appsData = (
  apps: typeof startData.navigation.apps = [fleet, monitoring, settings],
) => ({
  ...startData,
  navigation: {
    hash: "apps",
    version: 2,
    apps: [attention, ...apps, account],
  },
});
