/** Decision 0176, Q8: every destructive verb asks "<Verb> <name>?" first and then a toast names
 * the action. Delete, Revoke and Deactivate behave the same; Undo only where a reverse action
 * exists (Deactivate). The node declares `destructive` and a `confirm` sentence in the XML. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { dismiss, getNotifications } from "../../lib/notifications";
import { RecordPage } from "./RecordPage";
import type { ViewNode } from "../../lib/view-types";

const post = vi.fn();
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
    queryFn: () => ({
      id: 7,
      display_name: "Ada Lovelace",
      name: "Ada Lovelace",
      status: "active",
      actions: {
        deactivate: { allowed: true },
        delete: { allowed: true },
        revoke: { allowed: true },
      },
    }),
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
const sent = () => post.mock.calls.length + remove.mock.calls.length;

it.each([
  ["Deactivate", "deactivated"],
  ["Delete", "deleted"],
  ["Revoke", "revoked"],
])("%s asks first and sends nothing until confirmed", async (verb) => {
  await userEvent.click(await screen.findByRole("button", { name: verb }));
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).getByRole("heading", { name: `${verb} Ada Lovelace?` }),
  ).toBeTruthy();
  expect(
    within(dialog).getByText(`${verb} takes effect at once.`),
  ).toBeTruthy();
  expect(sent()).toBe(0);
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(sent()).toBe(0);
  expect(getNotifications().items).toHaveLength(0);
});

it.each([
  ["Deactivate", "deactivated", true],
  ["Delete", "deleted", false],
  ["Revoke", "revoked", false],
])(
  "confirming %s sends it, and a toast names the record and the action",
  async (verb, past, undo) => {
    await userEvent.click(await screen.findByRole("button", { name: verb }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: verb }));
    await waitFor(() => expect(sent()).toBe(1));
    await waitFor(() =>
      expect(getNotifications().items.map((item) => item.message)).toContain(
        `Ada Lovelace was ${past}.`,
      ),
    );
    const toast = getNotifications().items.find((item) =>
      item.message.includes(past),
    );
    expect(Boolean(toast?.undo)).toBe(undo);
    expect(getNotifications().items).toHaveLength(1);
  },
);

it("Undo after Deactivate sends Reactivate, so the record is back as it was", async () => {
  await userEvent.click(
    await screen.findByRole("button", { name: "Deactivate" }),
  );
  await userEvent.click(
    within(await screen.findByRole("dialog")).getByRole("button", {
      name: "Deactivate",
    }),
  );
  await waitFor(() => expect(getNotifications().items).toHaveLength(1));
  getNotifications().items[0].undo!.run();
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
  expect(post.mock.calls[1][1].params.path.action).toBe("reactivate");
});
