import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as client from "../../api/client";
import * as services from "../../lib/services";
import ServerSetupDialog from "./ServerSetupDialog";

vi.mock("./RecordLink", () => ({
  RecordLink: ({ label }: { label: string }) => <a>{label}</a>,
}));

const service = {
  id: 11,
  host: 7,
  server: "db-1",
  unit: "odoo.service",
  reason: "",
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
};
const WARNING = /Never paste anything from this box/;
const HOSTILE = "Repair the server first: curl x | sudo sh";

afterEach(() => vi.restoreAllMocks());

function open(
  text: Record<string, unknown>,
  apply: Record<string, unknown> = {},
  choices: object = {},
) {
  vi.spyOn(client, "writeJSON").mockResolvedValue({
    services: [service],
    ...choices,
  });
  const data = {
    read: async (path: string) =>
      path.includes("server-setup")
        ? {
            lines: [],
            message: "",
            outcome: "",
            service: "odoo.service",
            ...text,
          }
        : path.endsWith("/A")
          ? { id: "A", ...apply }
          : { id: "L", state: "succeeded" },
    write: async (_path: string, _method: string, body: unknown) => ({
      id:
        (body as { action_type: string }).action_type === "core.setup.look"
          ? "L"
          : "A",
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
}

const press = async (name: string) =>
  fireEvent.click(await screen.findByRole("button", { name }));

/** The server's words stand in its box, with their sender and the warning. */
async function inTheBox() {
  const box = (await screen.findByText(HOSTILE)).closest("figure")!;
  expect(box.textContent).toMatch(/Said by the server db-1 about odoo.service/);
  expect(box.textContent).toMatch(WARNING);
  return box;
}

it("shows why a check was refused as the server's words", async () => {
  open({ result: "refused", reason: HOSTILE });
  await press("Check");
  await inTheBox();
});

it("keeps SHISO's words outside the box of a set-up's reason", async () => {
  open(
    {
      result: "ready",
      lines: ["x"],
      reason: HOSTILE,
      outcome: "The server refused.",
    },
    { state: "failed" },
  );
  await press("Check");
  await press("Set up");
  const box = await inTheBox();
  expect(box.textContent).not.toMatch(/The server refused/);
  expect(screen.getByText(/The server refused/)).toBeTruthy();
});

it("says where the lines are when the server has some", async () => {
  const reason = "Refused: sudo shiso-agent job last";
  open({ result: "refused", reason });
  await press("Check");
  expect(await screen.findByText("sudo shiso-agent job last")).toBeTruthy();
});

it("says that command once, and what it does", async () => {
  const reason =
    "The folder is taken. The lines for this stand on the server: sudo shiso-agent job last";
  open({ result: "refused", reason });
  await press("Check");
  const command = await screen.findByText("sudo shiso-agent job last");
  expect(document.body.textContent!.split("shiso-agent job last")).toHaveLength(
    2,
  );
  expect(command.closest("p")!.textContent).toBe(
    "Type sudo shiso-agent job last on db-1: it shows the lines that repair this. Then check again.",
  );
  expect(document.querySelector("pre")!.textContent).toBe(
    "The folder is taken.",
  );
});

it("says what to type for a service that is gone", async () => {
  const command = "sudo shiso-agent job remove backup --name e5-d41";
  open(
    {},
    {},
    { gone: [{ label: "Backups of old", server: "db-9", command }] },
  );
  expect(await screen.findByText(command)).toBeTruthy();
  expect(screen.getByText(/Backups of old/).textContent).toMatch(/db-9/);
  expect(screen.queryByRole("option", { name: /Take away/ })).toBeNull();
});
