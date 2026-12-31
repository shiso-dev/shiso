import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as client from "../../api/client";
import { POLL_OPERATION_MS, POLL_WAITING_MS, waitPoll } from "../../lib/limits";
import * as services from "../../lib/services";
import ServerSetupDialog from "./ServerSetupDialog";

vi.mock("./RecordLink", () => ({
  RecordLink: ({ label, to }: { label: string; to: string }) => (
    <a href={to}>{label}</a>
  ),
}));

const service = {
  id: 11,
  host: 7,
  server: "db-1",
  unit: "odoo.service",
  reason: "",
  control: false,
  logs: false,
  parts: [
    {
      key: "backup",
      label: "Backups of a database",
      ready_label: "Backups of",
      reason: "",
      databases: [{ id: 3, name: "acme" }],
    },
  ],
  ready: [] as object[],
};
const done = {
  part: "backup",
  database: 3,
  name: "acme",
  label: "Backups of acme",
};

afterEach(() => vi.restoreAllMocks());

interface World {
  services?: object[];
  said?: object;
  look?: object;
  apply?: object;
  refusal?: Error;
  record?: object;
  choices?: object;
}

function open({
  services: given = [service],
  said,
  look,
  apply,
  refusal,
  record,
  choices,
}: World = {}) {
  vi.spyOn(client, "writeJSON").mockResolvedValue({
    services: given,
    ...choices,
  });
  const data = {
    read: vi.fn(async (path: string): Promise<object> =>
      path.includes("server-setup")
        ? {
            result: "ready",
            lines: ["root says"],
            reason: "",
            message: "",
            outcome: "",
            service: "odoo.service",
            ...said,
          }
        : path.endsWith("/A")
          ? { id: "A", state: "succeeded", ...apply }
          : { id: "L", state: "succeeded", ...look },
    ),
    write: vi.fn(async (_path: string, _method: string, body: unknown) => {
      const kind = (body as { action_type: string }).action_type;
      if (kind === "core.setup.look") return { id: "L" };
      if (refusal) throw refusal;
      return { id: "A" };
    }),
  };
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  vi.spyOn(services, "useServices").mockReturnValue({
    data,
    queryClient,
    startData: { csrf_token: "t" },
  } as unknown as ReturnType<typeof services.useServices>);
  const window = () =>
    render(
      <QueryClientProvider client={queryClient}>
        <ServerSetupDialog
          endpoint="/api/v1/models/tenancy.environment/"
          verb="set_up_server"
          record={{ id: 5, ...record }}
          close={() => cleanup()}
        />
      </QueryClientProvider>,
    );
  window();
  return { again: window };
}

const press = async (name: string) =>
  fireEvent.click(await screen.findByRole("button", { name }));
const button = (name: string) => screen.queryByRole("button", { name });
/** The footer's Close: the header's cross has the same name and stands first. */
const leave = () =>
  fireEvent.click(screen.getAllByRole("button", { name: "Close" }).at(-1)!);
const options = () => screen.getAllByRole("option").map((o) => o.textContent);

it("says what the window is for, and helps with the right it gives", async () => {
  open();
  expect(
    await screen.findByText(/SHISO can make these backups. Check only looks/),
  ).toBeTruthy();
  expect(
    screen.getByRole("button", { name: "Help: Start and stop" }),
  ).toBeTruthy();
});

it("names the server in a row of its own, and one choice is plain text", async () => {
  open();
  expect(await screen.findByText("db-1")).toBeTruthy();
  expect(screen.getByText("odoo.service")).toBeTruthy();
  expect(screen.getByText("Backups of acme")).toBeTruthy();
  expect(screen.queryByRole("combobox")).toBeNull();
});

it("asks for the service where there are several", async () => {
  open({ services: [service, { ...service, id: 12, server: "db-2" }] });
  const select = (await screen.findByRole("combobox")) as HTMLSelectElement;
  expect(select.required).toBe(true);
  expect(options()[0]).toBe("Choose the Odoo service");
});

it("leaves out what is ready, and never starts on taking away", async () => {
  open({ services: [{ ...service, ready: [done] }] });
  await screen.findByRole("combobox");
  expect(options()).toEqual([
    "Change what SHISO may do",
    "Take away: Backups of acme",
  ]);
});

it("offers what is ready again where the set-up is outdated", async () => {
  open({
    services: [{ ...service, ready: [done] }],
    choices: { outdated: true },
  });
  await screen.findByRole("combobox");
  expect(options()[0]).toBe("Backups of acme");
});

it("gives its notices the window's width, outside the label column", async () => {
  const command = "sudo shiso-agent job remove backup --name e5-d41";
  open({
    services: [{ ...service, reason: "Serves more than one client." }],
    choices: { gone: [{ label: "Backups of old", server: "db-9", command }] },
  });
  const notice = await screen.findByText("Serves more than one client.");
  expect(notice.closest("dl")).toBeNull();
  expect(screen.getByText(command).closest("dl")).toBeNull();
});

it("says that a set-up waits for approval, with a way to it", async () => {
  open({ choices: { waiting: "W" } });
  expect(await screen.findByText(/A set-up waits for approval/)).toBeTruthy();
  const link = screen.getByRole("link", { name: "Open it" });
  expect(link.getAttribute("href")).toBe("/operations/W");
});

it("says in full what is taken away, under the closed list", async () => {
  open({ services: [{ ...service, ready: [done] }] });
  const list = await screen.findByRole("combobox");
  fireEvent.change(list, { target: { value: "1" } });
  expect(
    screen.getByText(/can then no longer back up acme\. The backups stay/),
  ).toBeTruthy();
});

it("shows what was asked as the same rows, not editable", async () => {
  open({ look: { state: "running" } });
  await press("Check");
  expect(await screen.findByText(/The server is looking/)).toBeTruthy();
  expect(screen.getByText("Backups of acme")).toBeTruthy();
  expect(screen.getByText("db-1")).toBeTruthy();
  const tick = screen.getByRole("checkbox", { name: "Start and stop" });
  expect((tick as HTMLInputElement).disabled).toBe(true);
  // the sign of work stands where the next button will be
  expect(button("Check")!.dataset.loading).toBe("true");
});

it("shows Set up together with the server's words", async () => {
  open();
  await press("Check");
  await screen.findByRole("button", { name: "Set up" });
  expect(document.querySelector("pre")!.textContent).toBe("root says");
});

it("says Take away where something is taken away", async () => {
  open({
    services: [{ ...service, ready: [done] }],
    apply: { state: "running" },
  });
  fireEvent.change(await screen.findByRole("combobox"), {
    target: { value: "1" },
  });
  await press("Check");
  await press("Take away");
  expect(await screen.findByText("The server is taking it away.")).toBeTruthy();
});

it("says what Done means, with a way to the database", async () => {
  open();
  await press("Check");
  await press("Set up");
  const link = await screen.findByRole("link", { name: "acme" });
  expect(link.getAttribute("href")).toBe("/hosts/7?view=workspace&child=3");
  expect(link.closest("p")!.textContent).toBe(
    "SHISO can now back up acme. The set-up itself made no backup.",
  );
});

it("has nothing to do but close where nothing would change", async () => {
  open({ said: { result: "nothing", lines: [] } });
  await press("Check");
  const words = await screen.findByText(/Nothing to change/);
  expect(words.getAttribute("role")).toBe("status");
  expect(button("Check again")).toBeNull();
  expect(
    screen
      .getAllByRole("button", { name: "Close" })
      .map((one) => one.dataset.kind),
  ).toContain("primary");
});

it("goes back to the first step when the set-up is refused", async () => {
  const words = "Somebody checked this again.";
  open({ refusal: new client.WriteError(400, [words]) });
  await press("Check");
  await press("Set up");
  expect((await screen.findByRole("alert")).textContent).toContain(words);
  expect(button("Check")).toBeTruthy();
});

it("goes on with a check that was under way when it was closed", async () => {
  const { again } = open({ look: { state: "running" } });
  await press("Check");
  await screen.findByText(/The server is looking/);
  leave();
  again();
  expect(await screen.findByText(/The server is looking/)).toBeTruthy();
});

it("starts from the choice after an answer that was on the screen", async () => {
  const { again } = open();
  await press("Check");
  await screen.findByRole("button", { name: "Set up" });
  leave();
  again();
  await waitFor(() => expect(button("Check")).toBeTruthy());
  expect(screen.queryByText(/root says/)).toBeNull();
});

it("asks every two seconds for a minute, then every ten", () => {
  vi.spyOn(Date, "now").mockReturnValue(100_000);
  expect(waitPoll(99_000)).toBe(POLL_WAITING_MS);
  expect(waitPoll(39_000)).toBe(POLL_OPERATION_MS);
});

it("reads nothing of a check before one is asked for", async () => {
  open();
  await screen.findByRole("button", { name: "Check" });
  expect(vi.mocked(services.useServices().data.read)).not.toHaveBeenCalled();
});

it("asks every two seconds again for a check made long after the first", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open({ said: { result: "refused", reason: "no", lines: [] } });
  const reads: string[] = [];
  const data = services.useServices().data;
  let looks = 0;
  vi.mocked(data.read).mockImplementation(async (path: string) => {
    if (path.includes("server-setup"))
      return { result: "refused", reason: "no", lines: [], service: "s" };
    const id = path.split("/").at(-1)!;
    reads.push(id);
    const first = id === "L1" && reads.length === 1;
    return { id, state: first || id === "L2" ? "queued" : "succeeded" };
  });
  vi.mocked(data.write).mockImplementation(async () => ({ id: `L${++looks}` }));
  await press("Check");
  await press("Check again");
  await act(() => vi.advanceTimersByTimeAsync(120_000));
  await press("Check");
  await screen.findByText(/The server is looking/);
  await waitFor(() => expect(reads).toContain("L2"));
  await act(() => vi.advanceTimersByTimeAsync(4500));
  expect(reads.filter((id) => id === "L2").length).toBeGreaterThan(2);
  vi.useRealTimers();
});

it("keeps a sentence at the top while the server looks and after", async () => {
  open({ look: { state: "running" } });
  await press("Check");
  const looking = await screen.findByText(
    "The server is looking. Nothing changes.",
  );
  expect(looking.nextElementSibling?.tagName).toBe("DL");
});

it("stands the same place after the server's answer", async () => {
  open();
  await press("Check");
  const after = await screen.findByText(
    "The server has looked. Nothing has changed.",
  );
  expect(after.nextElementSibling?.tagName).toBe("DL");
});

it.each(["it runs as root", ""])(
  "says that the server refused a check, with the reason %s",
  async (reason) => {
    open({ said: { result: "refused", lines: [], reason } });
    await press("Check");
    const line = await screen.findByText("The server refused.");
    expect(line.getAttribute("role")).toBe("alert");
    expect(screen.queryAllByRole("figure")).toHaveLength(reason ? 1 : 0);
  },
);

it("says both losses again at the end", async () => {
  open({
    services: [{ ...service, control: true, ready: [done] }],
    said: { result: "ready" },
  });
  await screen.findByRole("combobox");
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "1" } });
  await press("Check");
  await press("Take away");
  expect(await screen.findByText("Done.")).toBeTruthy();
  expect(
    screen.getByText(/SHISO can no longer back up/).nextElementSibling
      ?.textContent,
  ).toBe("SHISO can no longer start, stop or read the log of this service.");
});
