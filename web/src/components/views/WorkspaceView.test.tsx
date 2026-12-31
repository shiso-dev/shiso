// While the next page loads, the shown address stays the old one (decision 0175): the trail written
// into it does not reach this screen, so the effect that writes it must not run on every draw.
import { render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import WorkspaceView from "./WorkspaceView";
import type { ModelConfig, ViewMetadata } from "../../lib/view-types";

const written = vi.hoisted(() => vi.fn());
const shown = vi.hoisted(() => ({
  pathname: "/projects/1",
  searchStr: "?view=workspace&child=7",
  href: "/projects/1?view=workspace&child=7",
  hash: "",
  state: {},
}));
vi.mock("../../lib/navigation", () => ({ rewriteAddress: written }));
vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => shown,
}));
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => vi.fn(),
  useRouter: () => router,
}));
const router = {};
vi.mock("../../lib/services", () => ({
  useServices: () => ({ navigation: { apps: [] } }),
}));
vi.mock("../../lib/use-scan-running", () => ({ useScanRunning: () => false }));
vi.mock("../../lib/use-open-create", () => ({ useOpenCreate: () => vi.fn() }));
vi.mock("../../lib/use-recent-record", () => ({ useRecentRecord: () => {} }));
vi.mock("../PageFrame", () => ({ useFramePlacement: () => () => {} }));
vi.mock("./RecordPage", () => ({ RecordPage: () => null }));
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

it("writes the trail once for a record that does not change", () => {
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity } },
  });
  const row = { id: 7, name: "Staging", kind: "staging" };
  const list = ["list", child, "workspace", "tenancy.Project", "project", "1"];
  client.setQueryData(["record", config.endpoint, "1"], { name: "Acme" });
  client.setQueryData(list, { results: [row] }, { updatedAt: 1 });
  client.setQueryData(["views", "environments"], { form: {} });
  // the opened record is newer than the list, as after a Save
  client.setQueryData(["record", child, "7"], row, { updatedAt: 2 });
  const page = () => (
    <QueryClientProvider client={client}>
      <WorkspaceView config={config} id="1" metadata={metadata} />
    </QueryClientProvider>
  );
  const view = render(page());
  for (let draw = 0; draw < 5; draw++) view.rerender(page());
  expect(written).toHaveBeenCalledTimes(1);
});
