/** The link a reset answers with stands at once: the page may still be reading itself again. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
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
// the second read of the record never answers
let reads = 0;
vi.mock("../../lib/view-data", () => ({
  recordQuery: () => ({
    queryKey: ["record", "/api/v1/models/accounts.user/", "7"],
    queryFn: () =>
      reads++
        ? new Promise(() => {})
        : {
            id: 7,
            display_name: "Partner hook",
            name: "Partner hook",
            status: "active",
            actions: {
              remove_next_secret: { allowed: true },
              reset_sign_in: { allowed: true },
              sign_out_everywhere: { allowed: true },
              deactivate: { allowed: true },
            },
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
          button("remove_next_secret", "Remove next secret"),
          button("reset_sign_in", "Reset sign-in"),
          button("sign_out_everywhere", "Sign out everywhere"),
          button("deactivate", "Turn off"),
        ],
      },
    ],
  },
} as never;

beforeEach(() => {
  client = new QueryClient();
  remove.mockResolvedValue({
    activation_url: "https://shiso.example.com/invite/abc",
    expires_at: "2027-01-03T10:00:00Z",
  });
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

it("shows the new link while the page is still being read again", async () => {
  await userEvent.click(
    await screen.findByRole("button", { name: "Reset sign-in" }),
  );
  const question = await screen.findByRole("dialog");
  await userEvent.click(
    within(question).getByRole("button", { name: "Reset sign-in" }),
  );
  expect(
    await screen.findByRole("dialog", { name: "New sign-in link" }),
  ).toBeTruthy();
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
  expect(reads).toBe(2);
});
