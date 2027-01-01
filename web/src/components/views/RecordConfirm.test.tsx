/** Buttons that ask first without destroying anything, and buttons without a handler of their own:
 * both reach the server. What a person confirms is what the page showed when they clicked. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { dismiss, getNotifications } from "../../lib/notifications";
import { RecordPage } from "./RecordPage";
import type { ViewNode } from "../../lib/view-types";

const write = vi.fn();
const polled = vi.fn();
vi.mock("@tanstack/react-router", () => ({
  useLocation: () => ({
    pathname: "/repositories/7",
    search: {},
    searchStr: "",
    href: "/repositories/7",
    hash: "",
    state: { breadcrumbs: [{ label: "Repositories", href: "/repositories" }] },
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
vi.mock("./CollectionView", () => ({
  Form: ({ node, run }: { node: ViewNode; run: (verb: string) => void }) => (
    <div>
      {node.children!.map((button) => (
        <button key={button.key} onClick={() => run(button.action ?? "")}>
          {button.label}
        </button>
      ))}
    </div>
  ),
}));
vi.mock("../../api/client", async (original) => ({
  ...(await original<object>()),
  writeJSON: (...args: unknown[]) => write(...args),
}));
vi.mock("../../lib/services", () => ({
  pollInterval: (...args: unknown[]) => {
    polled(...args);
    return false;
  },
  useServices: () => ({
    queryClient: client,
    startData: { csrf_token: "t" },
  }),
}));
let shown: Record<string, unknown>;
vi.mock("../../lib/view-data", () => ({
  recordQuery: () => ({ queryKey: KEY, queryFn: () => ({ ...shown }) }),
}));

const KEY = ["record", "/api/v1/models/source.repository/", "7"];
let client: QueryClient;
const config = {
  model: "source.Repository",
  endpoint: "/api/v1/models/source.repository/",
  route: "/repositories",
  label: "Repositories",
};
const button = (action: string, label: string, confirm = "") => ({
  key: action,
  type: "button",
  action,
  label,
  confirm,
});
const metadata = {
  actions: [],
  form: {
    key: "form",
    type: "form",
    label: "Repository",
    title: "address",
    children: [
      button("verify", "Verify"),
      button("fetch", "Fetch now"),
      button("confirm_host", "Confirm Git host", "Compare them."),
      button("new_key", "Create new key", "The old one is forgotten."),
    ],
  },
} as never;
const url = (verb: string) =>
  `/api/v1/models/source.repository/7/actions/${verb}`;
const said = () => getNotifications().items.map((item) => item.message);

beforeEach(() => {
  shown = {
    id: 7,
    address: "git@git.example.com:acme/x.git",
    offered_fingerprint: "SHA256:one",
    verifying: false,
    actions: {
      verify: { allowed: true },
      fetch: { allowed: true },
      confirm_host: { allowed: true },
      new_key: { allowed: true },
    },
  };
  client = new QueryClient();
  write.mockResolvedValue({});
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
const click = async (name: string) =>
  userEvent.click(await screen.findByRole("button", { name }));

it("sends the fingerprint the page showed, not one that arrived while the question was open", async () => {
  await click("Confirm Git host");
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("Compare them.")).toBeTruthy();
  expect(write).not.toHaveBeenCalled();
  shown = { ...shown, offered_fingerprint: "SHA256:two" };
  await act(() => client.refetchQueries({ queryKey: KEY }));
  const yes = within(dialog).getByRole("button", { name: "Confirm Git host" });
  expect(yes.dataset.kind).toBe("primary"); // it destroys nothing
  await userEvent.click(yes);
  expect(write).toHaveBeenCalledWith(url("confirm_host"), "POST", "t", {
    fingerprint: "SHA256:one",
  });
  await waitFor(() => expect(said()).toContain("Git host confirmed."));
});

it("a button without a handler of its own asks, then acts", async () => {
  await click("Create new key");
  const dialog = await screen.findByRole("dialog");
  await userEvent.click(
    within(dialog).getByRole("button", { name: "Create new key" }),
  );
  expect(write).toHaveBeenCalledWith(url("new_key"), "POST", "t");
  await waitFor(() => expect(said()).toContain("New key created."));
});

it("Verify starts a check, and the page follows it until it is over", async () => {
  await screen.findByRole("button", { name: "Verify" });
  expect(polled).toHaveBeenLastCalledWith("operation", "");
  shown = { ...shown, verifying: true };
  await click("Verify");
  expect(write).toHaveBeenCalledWith(url("verify"), "POST", "t");
  await waitFor(() => expect(said()).toContain("Verification started."));
  await waitFor(() =>
    expect(polled).toHaveBeenLastCalledWith("operation", "running"),
  );
});

/** Two buttons of one action, as the form declares them, and the two fingerprints. */
const asking = {
  actions: [],
  form: {
    ...(metadata as { form: ViewNode }).form,
    children: [
      {
        ...button("confirm_host", "Confirm Git host", "Compare them."),
        visible: [["host_fingerprint", "=", ""]],
        confirm_fields: "offered_fingerprint,host_fingerprint",
      },
      {
        ...button("confirm_host", "Confirm Git host", "It showed another key."),
        key: "confirm_host:primary",
        visible: [["host_fingerprint", "!=", ""]],
        confirm_fields: "offered_fingerprint,host_fingerprint",
      },
      {
        key: "access",
        type: "group",
        label: "Access",
        children: [
          {
            key: "host_fingerprint",
            type: "field",
            field: "host_fingerprint",
            label: "Confirmed fingerprint",
          },
          {
            key: "offered_fingerprint",
            type: "field",
            field: "offered_fingerprint",
            label: "New fingerprint",
          },
        ],
      },
    ],
  },
} as never;
const askAbout = async (host_fingerprint: string) => {
  cleanup();
  client.clear();
  shown = { ...shown, host_fingerprint };
  render(
    <QueryClientProvider client={client}>
      <RecordPage config={config} id="7" metadata={asking} />
    </QueryClientProvider>,
  );
  const buttons = await screen.findAllByRole("button", {
    name: "Confirm Git host",
  });
  await userEvent.click(buttons[0]);
  return within(await screen.findByRole("dialog"));
};

it("the question shows the fingerprint that is confirmed", async () => {
  const dialog = await askAbout("");
  expect(dialog.getByText("Compare them.")).toBeTruthy();
  expect(dialog.getByText("SHA256:one")).toBeTruthy();
  expect(dialog.queryByText("Confirmed fingerprint")).toBeNull();
});

it("a host that showed another key before is asked about in other words, with both", async () => {
  const dialog = await askAbout("SHA256:before");
  expect(dialog.getByText("It showed another key.")).toBeTruthy();
  expect(dialog.queryByText("Compare them.")).toBeNull();
  expect(dialog.getByText("SHA256:one")).toBeTruthy();
  expect(dialog.getByText("SHA256:before")).toBeTruthy();
});

it("Fetch now is followed too, and what it brought is read again", async () => {
  await screen.findByRole("button", { name: "Fetch now" });
  const read = vi.spyOn(client, "invalidateQueries");
  shown = { ...shown, fetching: true };
  await click("Fetch now");
  await waitFor(() => expect(said()).toContain("Fetch started."));
  await waitFor(() =>
    expect(polled).toHaveBeenLastCalledWith("operation", "running"),
  );
  read.mockClear();
  shown = { ...shown, fetching: false };
  await act(() => client.refetchQueries({ queryKey: KEY }));
  await waitFor(() =>
    expect(read).toHaveBeenCalledWith({ queryKey: ["related-records"] }),
  );
});

it("sends the change the question was about, not one that arrived while it was open", async () => {
  cleanup();
  client.clear();
  shown = {
    ...shown,
    open_change_id: 4,
    actions: { accept_change: { allowed: true } },
  };
  const page = {
    actions: [],
    form: {
      ...(metadata as { form: ViewNode }).form,
      children: [button("accept_change", "Accept this change", "Same one.")],
    },
  } as never;
  render(
    <QueryClientProvider client={client}>
      <RecordPage config={config} id="7" metadata={page} />
    </QueryClientProvider>,
  );
  await click("Accept this change");
  const dialog = await screen.findByRole("dialog");
  shown = { ...shown, open_change_id: 5 };
  await act(() => client.refetchQueries({ queryKey: KEY }));
  await userEvent.click(
    within(dialog).getByRole("button", { name: "Accept this change" }),
  );
  expect(write).toHaveBeenCalledWith(url("accept_change"), "POST", "t", {
    change: 4,
  });
});
