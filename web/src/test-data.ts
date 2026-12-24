import type { StartData } from "./api/start-data";
export const startData: StartData = {
  session: {
    idle_seconds: 3600,
    max_seconds: 43200,
    signed_in_at: 1_800_000_000,
    last_activity: 1_800_000_000,
    server_now: 1_800_000_000,
  },
  user: { id: 7, username: "sam", display_name: "Sam Operator" },
  authority: { is_administrator: true },
  page_size: 25,
  export_row_limit: 10000,
  navigation: {
    hash: "test-tree",
    version: 2,
    apps: [
      {
        key: "attention",
        label: "Attention",
        items: [
          {
            key: "attention",
            label: "Attention",
            route: "/attention",
            action: { type: "client", tag: "attention", parameters: {} },
          },
        ],
      },
      {
        key: "fleet",
        label: "Fleet",
        items: (["clients", "projects", "environments"] as const).map(
          (key) => ({
            key,
            label: key[0].toUpperCase() + key.slice(1),
            route: `/${key}`,
            action: {
              type: "window" as const,
              model: `tenancy.${key === "clients" ? "Client" : key === "projects" ? "Project" : "Environment"}`,
              views: ["list", "form"],
              parameters: {},
            },
          }),
        ),
      },
    ],
  },
  csrf_token: "server-csrf-token",
  server_time: "2026-10-28T12:00:00+00:00",
};

// The first render of a record page loads its views one lazy chunk after another, and vite-node
// transforms each one on first use. Under load that chain alone can outlast a test's waits, so
// a test file that mounts the app loads the chain once, in a hook with a longer limit.
export const warmViews = () =>
  Promise.all([
    import("./components/views/GenericModelPage"),
    import("./components/views/LazyRecordPage"),
    import("./components/views/RecordPage"),
    import("./components/views/RecordForm"),
    import("./components/views/FormView"),
    import("./components/views/ListView"),
  ]);
