import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
};
const choices = { services: [service] };
const said = {
  result: "ready",
  lines: ["SHISO may back up this Odoo:", "  <b>root</b> http://x"],
  reason: "",
  message: "",
  outcome: "",
  service: "odoo.service",
};

afterEach(() => vi.restoreAllMocks());

interface World {
  look?: Record<string, unknown>;
  text?: Record<string, unknown>;
  apply?: Record<string, unknown>;
}

function open({ look, text, apply }: World = {}) {
  const writes: [string, unknown][] = [];
  const operations: Record<string, Record<string, unknown>> = {
    L: { id: "L", state: "succeeded", ...look },
    A: {
      id: "A",
      state: "waiting_for_approval",
      action_type: "core.setup.apply",
      targets: [{ name: "db-1" }],
      plan_revision: 1,
      actions: { approve: { allowed: true } },
      ...apply,
    },
  };
  const asked = vi
    .spyOn(client, "writeJSON")
    .mockResolvedValue(structuredClone(choices));
  const data = {
    read: async (path: string) =>
      path.includes("server-setup")
        ? { ...said, ...text }
        : operations[path.split("/").at(-1)!],
    write: async (path: string, _method: string, body: unknown) => {
      writes.push([path, body]);
      const kind = (body as { action_type?: string }).action_type;
      return { id: kind === "core.setup.look" ? "L" : "A" };
    },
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
  return { writes, asked, queryClient, operations };
}

const press = async (name: string) =>
  fireEvent.click(await screen.findByRole("button", { name }));

it("asks for the choices once per opening", async () => {
  const { asked, queryClient } = open();
  await screen.findByRole("button", { name: "Check" });
  await queryClient.invalidateQueries();
  expect(asked).toHaveBeenCalledTimes(1);
});

it("checks with the database and the recorded ticks, then shows root's text plain", async () => {
  const { writes } = open();
  await press("Check");
  expect(await screen.findByText(/Said by the server db-1/)).toBeTruthy();
  expect(writes[0][1]).toEqual({
    action_type: "core.setup.look",
    action_version: 1,
    targets: [{ type: "host", id: 7 }],
    arguments: {
      environment: 5,
      part: "backup",
      action: "allow",
      control: true,
      logs: false,
      database: 3,
      service: 11,
    },
  });
  const box = document.querySelector("pre")!;
  expect(box.textContent).toContain("<b>root</b> http://x");
  expect(box.querySelector("a, b")).toBeNull();
  expect(screen.getByText(/Never paste anything from this box/)).toBeTruthy();
  // the server has no lines to type
  expect(screen.queryByText("sudo shiso-agent job last")).toBeNull();
});

it.each([
  [
    { result: "refused", reason: "role of others", lines: [] },
    "role of others",
  ],
  [
    { result: "", lines: [], message: "The server's answer cannot be shown." },
    "The server's answer cannot be shown.",
  ],
])("gives no way on but to check again: %o", async (text, words) => {
  open({ text });
  await press("Check");
  expect(await screen.findByText(words)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Set up" })).toBeNull();
  await press("Check again");
  expect(await screen.findByRole("button", { name: "Check" })).toBeTruthy();
});

it("says so when there is nothing to do", async () => {
  open({ text: { result: "nothing", lines: [] } });
  await press("Check");
  expect(await screen.findByText(/Nothing to change/)).toBeTruthy();
});

it("approves with the same box, and only once it has been read", async () => {
  open();
  await press("Check");
  await press("Set up");
  expect(
    await screen.findByRole("heading", { name: "Approve operation" }),
  ).toBeTruthy();
  expect(await screen.findByText(/Said by the server db-1/)).toBeTruthy();
});

it("says who can approve when this person cannot", async () => {
  open({
    apply: {
      actions: {
        approve: { allowed: false, reason: "Somebody else has to approve." },
      },
    },
  });
  await press("Check");
  await press("Set up");
  expect(await screen.findByText("Somebody else has to approve.")).toBeTruthy();
});

it.each([
  ["succeeded", "", "Done."],
  [
    "failed",
    "The server changed since you read this.",
    "The server changed since you read this.",
  ],
  ["needs_attention", "", "The set-up did not finish."],
])("ends with a screen: %s %s", async (state, outcome, words) => {
  open({ apply: { state }, text: { outcome } });
  await press("Check");
  await press("Set up");
  expect(await screen.findByText(new RegExp(words))).toBeTruthy();
});

it("says so when the look did not finish", async () => {
  open({
    look: { state: "failed" },
    text: { result: "", lines: [], message: "The server has not answered." },
  });
  await press("Check");
  await waitFor(() =>
    expect(screen.getByText("The server has not answered.")).toBeTruthy(),
  );
});

it("shows the server's reason beside why a set-up did not do it", async () => {
  open({
    apply: { state: "failed" },
    text: { outcome: "The server refused.", reason: "the database is open" },
  });
  await press("Check");
  await press("Set up");
  expect(await screen.findByText(/the database is open/)).toBeTruthy();
});

it.each(["rejected", "cancelled"])(
  "says a %s set-up was not run",
  async (state) => {
    open({
      apply: { state },
      text: { outcome: "The server has not answered." },
    });
    await press("Check");
    await press("Set up");
    expect(await screen.findByText(/The set-up was not run/)).toBeTruthy();
  },
);

it("can be tried again when what the server said cannot be read", async () => {
  open({ text: undefined });
  vi.spyOn(services.useServices().data, "read").mockRejectedValue(
    new Error("no"),
  );
  await press("Check");
  expect(
    await screen.findByRole("button", { name: /again|retry/i }),
  ).toBeTruthy();
});
