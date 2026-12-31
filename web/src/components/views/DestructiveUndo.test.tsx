/** Undo after Deactivate refetches the record (blocker 2 of the P8 verdict): the page must not keep
 * showing the old status, and the toast names the reactivation. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { dismiss, getNotifications } from "../../lib/notifications";
import { RecordPage } from "./RecordPage";
import type { ViewNode } from "../../lib/view-types";

const post = vi.fn();
const fetched = vi.fn();
const remove = vi.fn();
vi.mock("@tanstack/react-router", () => ({
  useLocation: () => ({
    pathname: "/people/7",
    search: {},
    searchStr: "",
    href: "/people/7",
    hash: "",
    state: { breadcrumbs: [{ label: "People", href: "/people" }] },
  }),
  useNavigate: () => vi.fn(),
  useRouter: () => ({ history: { replace: vi.fn(), flush: vi.fn() } }),
}));
vi.mock("../PageFrame", () => ({ useRecordFrameHost: () => null }));
vi.mock("../../lib/commands", async (original) => ({
  ...(await original<object>()),
  usePageCommands: () => undefined,
}));
vi.mock("../../lib/use-recent-record", () => ({
  useRecentRecord: () => undefined,
}));
vi.mock("../../lib/use-open-create", () => ({ useOpenCreate: () => vi.fn() }));
vi.mock("./CreateButton", () => ({ RecordNew: () => null }));
// The real form draws the gear through a portal; this one lists the declared buttons, which is
// all RecordPage needs to be driven through its `run`.
vi.mock("./CollectionView", () => ({
  Form: ({ node, run }: { node: ViewNode; run: (verb: string) => void }) => (
    <div>
      {node.children![0].children!.map((button) => (
        <button key={button.key} onClick={() => run(button.action ?? "")}>
          {button.label}
        </button>
      ))}
    </div>
  ),
}));
vi.mock("../../api/client", async (original) => ({
  ...(await original<object>()),
  writeJSON: (...args: unknown[]) => remove(...args),
}));
vi.mock("../../lib/services", () => ({
  pollInterval: () => false,
  useServices: () => ({
    queryClient: client,
    startData: { csrf_token: "t" },
    api: { POST: post },
  }),
}));
vi.mock("../../lib/view-data", () => ({
  recordQuery: () => ({
    queryKey: ["record", "/api/v1/models/accounts.user/", "7"],
    queryFn: () => (
      fetched(),
      {
        id: 7,
        display_name: "Ada Lovelace",
        name: "Ada Lovelace",
        status: "active",
        actions: {
          deactivate: { allowed: true },
          delete: { allowed: true },
          revoke: { allowed: true },
          archive: { allowed: true },
        },
      }
    ),
  }),
}));

let client: QueryClient;
const config = {
  model: "accounts.User",
  endpoint: "/api/v1/models/accounts.user/",
  route: "/people",
  label: "People",
};
const button = (action: string, label: string) => ({
  key: action,
  type: "button",
  action,
  label,
  kind: "menu",
  destructive: true,
  confirm: `${label} takes effect at once.`,
});
const metadata = {
  actions: [],
  form: {
    key: "form",
    type: "form",
    label: "Person",
    title: "display_name",
    children: [
      {
        key: "header",
        type: "header",
        children: [
          button("deactivate", "Deactivate"),
          button("delete", "Delete"),
          button("revoke", "Revoke"),
          button("archive", "Archive"),
        ],
      },
    ],
  },
} as never;

beforeEach(() => {
  client = new QueryClient();
  post.mockResolvedValue({ response: { ok: true } });
  remove.mockResolvedValue({});
  render(
    <QueryClientProvider client={client}>
      <RecordPage config={config} id="7" metadata={metadata} />
    </QueryClientProvider>,
  );
});
afterEach(() => {
  getNotifications().items.forEach((item) => dismiss(item.id));
  vi.clearAllMocks();
});
it("Undo refetches the record and toasts the reactivation", async () => {
  await userEvent.click(
    await screen.findByRole("button", { name: "Deactivate" }),
  );
  await userEvent.click(
    within(await screen.findByRole("dialog")).getByRole("button", {
      name: "Deactivate",
    }),
  );
  await waitFor(() => expect(getNotifications().items).toHaveLength(1));
  await waitFor(() => expect(fetched).toHaveBeenCalledTimes(2));
  getNotifications().items[0].undo!.run();
  await waitFor(() => expect(fetched).toHaveBeenCalledTimes(3));
  expect(getNotifications().items.map((item) => item.message)).toContain(
    "Ada Lovelace was reactivated.",
  );
});
it("Undo after Archive calls unarchive", async () => {
  await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
  await userEvent.click(
    within(await screen.findByRole("dialog")).getByRole("button", {
      name: "Archive",
    }),
  );
  await waitFor(() => expect(getNotifications().items).toHaveLength(1));
  await waitFor(() => expect(fetched).toHaveBeenCalledTimes(2));
  post.mockClear();
  getNotifications().items[0].undo!.run();
  await waitFor(() => expect(fetched).toHaveBeenCalledTimes(3));
  expect(JSON.stringify(post.mock.calls)).toContain("unarchive");
});
