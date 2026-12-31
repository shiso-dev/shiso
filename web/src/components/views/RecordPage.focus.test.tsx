/** A window that closes while a message is still open: the heading takes the focus when the message
 * closes too, not only when the window does. */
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
import { closeErrorDialog, showErrorDialog } from "../../lib/error-dialog";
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
  useRouter: () => ({ history: { replace: vi.fn() } }),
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
      <h1>x</h1>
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
      <main>
        <RecordPage config={config} id="7" metadata={metadata} />
      </main>
    </QueryClientProvider>,
  );
});
afterEach(() => {
  cleanup();
  getNotifications().items.forEach((item) => dismiss(item.id));
  vi.clearAllMocks();
});
const click = async (name: string) =>
  userEvent.click(await screen.findByRole("button", { name }));

it("gives the heading the focus once the message is closed", async () => {
  await userEvent.click(
    await screen.findByRole("button", { name: "Confirm Git host" }),
  );
  const dialog = await screen.findByRole("dialog");
  act(() =>
    showErrorDialog({ kind: "message", title: "t", message: "m", facts: [] }),
  );
  await userEvent.click(
    within(dialog).getByRole("button", { name: "Cancel" }),
  );
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await act(() => new Promise((done) => requestAnimationFrame(done)));
  (document.activeElement as HTMLElement).blur(); // its button is gone
  act(() => closeErrorDialog());
  const heading = screen.getByRole("heading", { level: 1 });
  await waitFor(() => expect(document.activeElement).toBe(heading));
});
