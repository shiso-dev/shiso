// The form beside the list belongs to one record: another record, or a child of it, starts anew.
import { useState } from "react";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { it, vi } from "vitest";
import WorkspaceView from "./WorkspaceView";
import type { ModelConfig, ViewMetadata } from "../../lib/view-types";

const shown = vi.hoisted(() => ({
  pathname: "/projects/1",
  searchStr: "",
  href: "/projects/1",
  hash: "",
  state: {},
}));
vi.mock("../../lib/navigation", () => ({ rewriteAddress: vi.fn() }));
vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => shown,
}));
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => vi.fn(),
  useRouter: () => ({}),
}));
vi.mock("../../lib/services", () => ({
  useServices: () => ({ navigation: { apps: [] } }),
}));
vi.mock("../../lib/use-scan-running", () => ({ useScanRunning: () => false }));
vi.mock("../../lib/use-open-create", () => ({ useOpenCreate: () => vi.fn() }));
vi.mock("../../lib/use-recent-record", () => ({ useRecentRecord: () => {} }));
vi.mock("../PageFrame", () => ({ useFramePlacement: () => () => {} }));
// like the real form, it keeps what it was opened with for as long as it lives
vi.mock("./RecordPage", () => ({
  RecordPage: ({
    config,
    id,
  }: {
    config: { endpoint: string };
    id: string;
  }) => {
    const [opened] = useState(`${config.endpoint}${id}`);
    return <p>opened {opened}</p>;
  },
}));
vi.mock("./RecordPager", () => ({ RecordPager: () => null }));
vi.mock("./CreateButton", () => ({ RecordNew: () => null }));
vi.mock("./WorkspacePane", () => ({
  WorkspacePane: () => null,
  markOf: () => undefined,
}));

const child = "/api/v1/models/tenancy.environment/";
const config = {
  model: "tenancy.Project",
  route: "/projects",
  endpoint: "/api/v1/models/tenancy.project/",
  label: "Projects",
} as ModelConfig;
const metadata = {
  form: { title: "name" },
  actions: [],
  workspace: {
    model: "environments",
    parent_filter: "project",
    title: "name",
    group_by: "kind",
    groups: [],
    resource: { endpoint: child },
  },
} as unknown as ViewMetadata;

function open() {
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity } },
  });
  for (const id of ["1", "2"]) {
    client.setQueryData(["record", config.endpoint, id], { name: "Acme" });
    client.setQueryData(
      ["list", child, "workspace", "tenancy.Project", "project", id],
      { results: [{ id: 1, name: "Staging", kind: "staging" }] },
    );
  }
  client.setQueryData(["views", "environments"], { form: {} });
  const page = (id: string) => (
    <QueryClientProvider client={client}>
      <WorkspaceView config={config} id={id} metadata={metadata} />
    </QueryClientProvider>
  );
  const view = render(page("1"));
  return (id: string) => view.rerender(page(id));
}

it("opens the form anew for the next record", () => {
  shown.searchStr = "";
  const show = open();
  screen.getByText(`opened ${config.endpoint}1`);
  show("2");
  screen.getByText(`opened ${config.endpoint}2`);
});

it("opens the form anew for a child with the same number", () => {
  shown.searchStr = "";
  const show = open();
  shown.searchStr = "?child=1";
  show("1");
  screen.getByText(`opened ${child}1`);
});
