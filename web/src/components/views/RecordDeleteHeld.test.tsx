/** Decision 0175: a deleted record stays drawn while the list loads and is never read again
 * (it would be a 404 in the console). */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { dismiss, getNotifications } from "../../lib/notifications";
import { RecordPage } from "./RecordPage";
import type { ViewNode } from "../../lib/view-types";

const post = vi.fn();
const reads = vi.fn();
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
    queryFn: () => {
      reads();
      return {
        id: 7,
        display_name: "Ada Lovelace",
        name: "Ada Lovelace",
        status: "active",
        actions: {
          deactivate: { allowed: true },
          delete: { allowed: true },
          revoke: { allowed: true },
        },
      };
    },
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

it("after Delete the record is not read again and stays drawn", async () => {
  await screen.findByRole("button", { name: "Delete" });
  await waitFor(() => expect(reads).toHaveBeenCalledTimes(1));
  await userEvent.click(screen.getByRole("button", { name: "Delete" }));
  await userEvent.click(
    within(await screen.findByRole("dialog")).getByRole("button", {
      name: "Delete",
    }),
  );
  await waitFor(() => expect(remove).toHaveBeenCalledTimes(1));
  await waitFor(() =>
    expect(getNotifications().items.map((item) => item.message)).toContain(
      "Ada Lovelace was deleted.",
    ),
  );
  expect(reads).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "Delete" })).toBeTruthy();
});
