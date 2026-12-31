/** M06-5 security review 3, findings 10 and 13: an action other than the built-in verbs
 * (Deactivate, Delete, Revoke) asks "<Label>?" with the record's name in the text, and its toast
 * is a sentence ("Next secret removed."), built once here from the button's label. */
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
      display_name: "Partner hook",
      name: "Partner hook",
      status: "active",
      actions: {
        remove_next_secret: { allowed: true },
        reset_sign_in: { allowed: true },
        sign_out_everywhere: { allowed: true },
        deactivate: { allowed: true },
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

it.each([
  ["Remove next secret", "Remove next secret?", "Next secret removed."],
  ["Reset sign-in", "Reset sign-in?", "Sign-in reset."],
  ["Sign out everywhere", "Sign out everywhere?", "Signed out everywhere."],
])(
  "%s asks a real question with the record's name in the text, then the toast is a sentence",
  async (label, title, toast) => {
    await userEvent.click(await screen.findByRole("button", { name: label }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: title })).toBeTruthy();
    expect(within(dialog).getByText("Partner hook")).toBeTruthy();
    expect(
      within(dialog).getByText(`${label} takes effect at once.`),
    ).toBeTruthy();
    expect(remove).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: label }));
    await waitFor(() =>
      expect(getNotifications().items.map((item) => item.message)).toEqual([
        toast,
      ]),
    );
  },
);

it("a built-in verb keeps its wording, whatever its button says", async () => {
  await userEvent.click(
    await screen.findByRole("button", { name: "Turn off" }),
  );
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).getByRole("heading", { name: "Turn off Partner hook?" }),
  ).toBeTruthy();
  await userEvent.click(
    within(dialog).getByRole("button", { name: "Turn off" }),
  );
  await waitFor(() =>
    expect(getNotifications().items.map((item) => item.message)).toContain(
      "Partner hook was deactivated.",
    ),
  );
});
