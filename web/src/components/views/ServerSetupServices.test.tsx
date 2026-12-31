import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as client from "../../api/client";
import * as services from "../../lib/services";
import ServerSetupDialog from "./ServerSetupDialog";

vi.mock("./RecordLink", () => ({
  RecordLink: ({ label }: { label: string }) => <a>{label}</a>,
}));

const service = (id: number, unit: string, given: object = {}) => ({
  id,
  host: id * 10,
  server: `db-${id}`,
  unit,
  reason: "",
  control: true,
  logs: false,
  parts: [
    {
      key: "backup",
      label: "Backups of a database",
      ready_label: "Backups of",
      reason: "",
      databases: [{ id, name: unit }],
    },
  ],
  ready: [],
  ...given,
});

afterEach(() => vi.restoreAllMocks());

function open(list: object[]) {
  const writes: { targets: unknown; arguments: Record<string, unknown> }[] = [];
  vi.spyOn(client, "writeJSON").mockResolvedValue({ services: list });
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

const field = async () =>
  (await screen.findByRole("combobox", {
    name: "Odoo service",
  })) as HTMLSelectElement;
const pick = async (id: number) =>
  fireEvent.change(await field(), { target: { value: String(id) } });
const checkButton = () =>
  screen.getByRole("button", { name: "Check" }) as HTMLButtonElement;

it("asks which of several services, with no default, and sends it", async () => {
  const writes = open([
    service(1, "odoo.service"),
    service(2, "odoo2.service", { logs: true }),
  ]);
  const select = await field();
  expect(select.value).toBe("");
  expect(select.required).toBe(true);
  expect(checkButton().disabled).toBe(true);
  expect(screen.queryByRole("checkbox")).toBeNull();
  await pick(2);
  fireEvent.click(checkButton());
  await screen.findByText(/Nothing to change/);
  expect(writes[0].targets).toEqual([{ type: "host", id: 20 }]);
  expect(writes[0].arguments).toMatchObject({
    service: 2,
    database: 2,
    logs: true,
  });
  expect(screen.getByText("odoo2.service")).toBeTruthy();
  expect(screen.getByText("db-2")).toBeTruthy();
});

it("shows why a chosen service or a part cannot be set up", async () => {
  open([
    service(1, "odoo.service", { reason: "This Odoo runs in Docker." }),
    service(2, "odoo2.service", {
      parts: [
        {
          key: "deploy",
          label: "Deploys",
          reason: "Exactly one is needed.",
          databases: [],
        },
      ],
    }),
  ]);
  await pick(1);
  expect(screen.getByText("This Odoo runs in Docker.")).toBeTruthy();
  expect(checkButton().disabled).toBe(true);
  await pick(2);
  const deploys = screen.getByRole("option", {
    name: "Deploys: Exactly one is needed.",
  }) as HTMLOptionElement;
  expect(deploys.disabled).toBe(true);
});
