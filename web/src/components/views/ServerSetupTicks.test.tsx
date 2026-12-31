import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as client from "../../api/client";
import * as services from "../../lib/services";
import ServerSetupDialog from "./ServerSetupDialog";

vi.mock("./RecordLink", () => ({
  RecordLink: ({ label }: { label: string }) => <a>{label}</a>,
}));

const backup = { part: "backup", database: 3, label: "Backups of acme" };
const restore = { part: "restoretest", database: 0, label: "Restore test" };

afterEach(() => vi.restoreAllMocks());

function open(given: Record<string, unknown> = {}) {
  const writes: { arguments: Record<string, unknown> }[] = [];
  const service = {
    id: 11,
    host: 7,
    server: "db-1",
    unit: "odoo.service",
    control: true,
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
    ready: [],
    reason: "",
    ...given,
  };
  vi.spyOn(client, "writeJSON").mockResolvedValue({ services: [service] });
  const data = {
    read: async (path: string) =>
      path.includes("server-setup")
        ? { result: "nothing", lines: [], reason: "", message: "" }
        : { id: "L", state: "succeeded" },
    write: async (_path: string, _method: string, body: unknown) => {
      writes.push(body as (typeof writes)[number]);
      return { id: "L" };
    },
  };
  const queryClient = new QueryClient();
  vi.spyOn(services, "useServices").mockReturnValue({
    data,
    queryClient,
    startData: { csrf_token: "t" },
  } as unknown as ReturnType<typeof services.useServices>);
  render(
    <QueryClientProvider client={queryClient}>
      <ServerSetupDialog
        endpoint="/api/v1/models/tenancy.environment/"
        verb="set_up_server"
        record={{ id: 5 }}
        close={() => {}}
      />
    </QueryClientProvider>,
  );
  return writes;
}

const box = async (name: string) =>
  (await screen.findByRole("checkbox", { name })) as HTMLInputElement;
const choose = (label: string) =>
  fireEvent.change(screen.getByRole("combobox"), {
    target: {
      value: [...screen.getAllByRole("option")]
        .find((option) => option.textContent === label)!
        .getAttribute("value"),
    },
  });
const check = async () => {
  fireEvent.click(screen.getByRole("button", { name: "Check" }));
  await screen.findByText(/Nothing to change/);
};

it("starts from the server's ticks and sends what is ticked", async () => {
  const writes = open();
  expect((await box("Start and stop")).checked).toBe(true);
  expect((await box("Logs")).checked).toBe(false);
  fireEvent.click(await box("Logs"));
  await check();
  expect(writes[0].arguments).toMatchObject({ control: true, logs: true });
  expect((await box("Start and stop")).checked).toBe(true);
  expect((await box("Logs")).checked).toBe(true);
});

it("offers to change the ticks only where something is set up", async () => {
  open();
  await box("Logs");
  expect(
    screen.queryByRole("option", { name: "Change what SHISO may do" }),
  ).toBeNull();
});

it.each([
  [true, "allow"],
  [false, "remove"],
])("changes the ticks alone, start and stop %s", async (control, action) => {
  const writes = open({ ready: [backup] });
  await box("Logs");
  choose("Change what SHISO may do");
  if (!control) fireEvent.click(await box("Start and stop"));
  await check();
  expect(writes[0].arguments).toEqual({
    environment: 5,
    service: 11,
    part: "service",
    action,
    control,
    logs: false,
  });
});

const LAST =
  "SHISO may then no longer start, stop or read the log of this service.";

it("takes the ticks away with the last thing that is set up", async () => {
  const writes = open({ ready: [backup], logs: true });
  await box("Logs");
  choose("Take away: Backups of acme");
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.getByText(LAST)).toBeTruthy();
  await check();
  expect(writes[0].arguments).toMatchObject({ control: false, logs: false });
  expect(screen.getByText(LAST)).toBeTruthy();
});

it("says nothing about rights that go where none was given", async () => {
  open({ ready: [backup], control: false, logs: false });
  await screen.findByRole("combobox");
  choose("Take away: Backups of acme");
  expect(screen.queryByText(LAST)).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  await check();
  expect(screen.queryByText(LAST)).toBeNull();
});

it("keeps the ticks when something else stays set up", async () => {
  open({ ready: [backup, restore] });
  await box("Logs");
  choose("Take away: Backups of acme");
  expect((await box("Start and stop")).checked).toBe(true);
});

it("says both losses one after the other, before and after", async () => {
  open({ ready: [backup], logs: true });
  await box("Logs");
  choose("Take away: Backups of acme");
  const first = screen.getByText(/SHISO can then no longer back up/);
  expect(first.nextElementSibling?.textContent).toBe(LAST);
});
