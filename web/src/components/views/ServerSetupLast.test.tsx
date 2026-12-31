import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as client from "../../api/client";
import * as services from "../../lib/services";
import AllowOperationsDialog from "./AllowOperationsDialog";
import "./EnvironmentSummary";
import { fields } from "./Fields";
import { SaidBox } from "./ServerSaid";
import "./ServerReason";
import ServerSetupDialog from "./ServerSetupDialog";

vi.mock("./RecordLink", () => ({
  RecordLink: ({ label, to }: { label: string; to: string }) => (
    <a href={to}>{label}</a>
  ),
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

function provide(data: object = {}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  vi.spyOn(services, "useServices").mockReturnValue({
    data,
    queryClient,
    startData: { csrf_token: "t" },
  } as unknown as ReturnType<typeof services.useServices>);
  return queryClient;
}

const show = (queries: QueryClient, what: React.ReactElement) =>
  render(<QueryClientProvider client={queries}>{what}</QueryClientProvider>);

function summary(record: object) {
  const Summary = fields.get("environment_summary")!;
  const latest_operation = { id: "L", summary: "Check", status: "Succeeded" };
  show(
    provide(),
    <Summary
      value={{ runtime: {}, databases: [], latest_operation }}
      node={{} as never}
      record={{ id: 1, ...record }}
    />,
  );
}

it("links an operation once: not again as the latest one", () => {
  summary({ server_setup_operation: "L" });
  expect(screen.queryByText("Latest operation")).toBeNull();
  cleanup();
  summary({ server_setup_operation: "other" });
  expect(screen.getByText("Latest operation")).toBeTruthy();
});

it("says on the page of a refused check that the server refused", async () => {
  const Reason = fields.get("server_reason")!;
  const read = vi.fn(async () => ({
    result: "refused",
    reason: "it runs as root",
    service: "odoo.service",
  }));
  show(
    provide({ read }),
    <Reason value="db-1" node={{} as never} record={{ id: "L" }} />,
  );
  expect(await screen.findByText("The server refused.")).toBeTruthy();
});

it("makes a choice list of a wide window at most half wide from 768 px", () => {
  const css = readFileSync(
    join(process.cwd(), "src/components/views/Views.module.css"),
    "utf8",
  );
  expect(css).toMatch(
    /@media \(min-width: 48rem\) \{\s*\.modal\[data-wide\] \.fieldInput select \{\s*max-inline-size: 50%;/,
  );
});

const service = {
  id: 11,
  host: 7,
  server: "db-1",
  unit: "odoo.service",
  reason: "",
  control: false,
  logs: false,
  parts: [],
  ready: [{ part: "backup", database: 3, name: "acme", label: "Backups" }],
};

async function takeAway(result: string) {
  vi.spyOn(client, "writeJSON").mockResolvedValue({ services: [service] });
  const read = vi.fn(async (path: string) =>
    path.includes("server-setup")
      ? { result, lines: ["root"], reason: "", message: "", service: "o" }
      : { id: "L", state: "succeeded" },
  );
  const write = vi.fn(async (_path: string, _method: string, body: object) =>
    JSON.stringify(body).includes("look") ? { id: "L" } : { id: "A" },
  );
  show(
    provide({ read, write }),
    <ServerSetupDialog
      endpoint="/api/v1/models/tenancy.environment/"
      verb="change_server_setup"
      record={{ id: 5 }}
      close={() => {}}
    />,
  );
  const choice = (await screen.findByRole("combobox")) as HTMLSelectElement;
  const away = [...choice.options].find((o) => o.text.startsWith("Take away"))!;
  fireEvent.change(choice, { target: { value: away.value } });
}
const press = async (name: string) =>
  fireEvent.click(await screen.findByRole("button", { name }));
const GONE =
  "SHISO can no longer back up acme. The backups stay on the server.";

it("says before the check what taking away ends and what stays", async () => {
  await takeAway("ready");
  expect(
    screen.getByText(
      "SHISO can then no longer back up acme. The backups stay on the server.",
    ),
  ).toBeTruthy();
  expect(screen.getAllByText("Take away: Backups")).toHaveLength(1);
});

it("says it again when it is done", async () => {
  await takeAway("ready");
  await press("Check");
  await press("Take away");
  expect(await screen.findByText(GONE)).toBeTruthy();
});

it("says it too where the server had nothing left to take away", async () => {
  await takeAway("nothing");
  await press("Check");
  expect(await screen.findByText(new RegExp(GONE))).toBeTruthy();
  expect(screen.queryByText(/is set up this way/)).toBeNull();
});

it("says in the window that the server's yes arrived", async () => {
  vi.useFakeTimers();
  vi.spyOn(client, "writeJSON").mockResolvedValue({ command: "line" });
  const host = (agent_permissions: string) => ({ id: 1, agent_permissions });
  const read = vi
    .spyOn(client, "readJSON")
    .mockResolvedValue(host("Monitoring only"));
  const queries = provide();
  const invalidated = vi.spyOn(queries, "invalidateQueries");
  show(
    queries,
    <AllowOperationsDialog
      endpoint="/api/v1/models/agents.host/"
      record={host("Monitoring only")}
      close={() => {}}
    />,
  );
  const wait = (ms: number) =>
    act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
  await wait(0);
  expect(screen.getByText("Monitoring only")).toBeTruthy();
  expect(invalidated).not.toHaveBeenCalled();
  read.mockResolvedValue(host("Operations allowed since 3 January 2027"));
  await wait(2000);
  await wait(10);
  expect(
    screen.getByText("Operations allowed since 3 January 2027"),
  ).toBeTruthy();
  expect(invalidated).toHaveBeenCalledWith({ queryKey: ["chatter"] });
});

it("leaves out only the one sentence that SHISO says itself", () => {
  const text = "SHARED x: sudo shiso-agent job last\nsecond line";
  render(
    <SaidBox server="db-1" service="odoo">
      {text}
    </SaidBox>,
  );
  expect(document.querySelector("pre")!.textContent).toBe(text);
});
