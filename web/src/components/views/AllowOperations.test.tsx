import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as client from "../../api/client";
import * as services from "../../lib/services";
import AllowOperationsDialog from "./AllowOperationsDialog";
import { installCommand } from "./AddServer";

const issued = { platform_url: "https://shiso.example.com", release_key: null };

beforeEach(() => {
  vi.spyOn(client, "readJSON").mockResolvedValue({ id: 1 });
});
afterEach(() => vi.restoreAllMocks());

function open(queries: QueryClient, answers = true) {
  vi.spyOn(services, "useServices").mockReturnValue({
    queryClient: queries,
    startData: { csrf_token: "t" },
  } as unknown as ReturnType<typeof services.useServices>);
  if (answers)
    vi.spyOn(client, "writeJSON").mockResolvedValue({ command: "line" });
  render(
    <QueryClientProvider client={queries}>
      <AllowOperationsDialog
        endpoint="/api/v1/models/agents.host/"
        record={{ id: 1 }}
        close={() => {}}
      />
    </QueryClientProvider>,
  );
}

it("puts SHISO's key into the install command, and never says yes itself", () => {
  const command = installCommand({ ...issued, approval_key: "KEY=" });
  expect(command).toContain(" --approval-key KEY=");
  expect(command).not.toContain("--allow-jobs");
  expect(installCommand({ ...issued, approval_key: "" })).not.toContain(
    "--approval-key",
  );
});

it("names the server, and says what a removal takes with it", async () => {
  vi.spyOn(services, "useServices").mockReturnValue({
    queryClient: new QueryClient(),
    startData: { csrf_token: "t" },
  } as unknown as ReturnType<typeof services.useServices>);
  vi.spyOn(client, "writeJSON").mockResolvedValue({
    command: "sudo shiso-agent job allow server --approval-key KEY=",
    key: "KEY=",
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AllowOperationsDialog
        endpoint="/api/v1/models/agents.host/"
        record={{ id: 1, name: "erp-prod-01" }}
        close={() => {}}
      />
    </QueryClientProvider>,
  );
  expect(
    await screen.findByText(
      "sudo shiso-agent job allow server --approval-key KEY=",
    ),
  ).toBeTruthy();
  expect(
    screen.getByRole("heading", { name: "Allow operations on erp-prod-01" }),
  ).toBeTruthy();
  expect(screen.getByRole("button", { name: "Copy command" })).toBeTruthy();
  expect(screen.queryByText("KEY=")).toBeNull();
  expect(screen.getByText(/also removes every setup/)).toBeTruthy();
});

it("reads the server's page again while it is open", async () => {
  vi.useFakeTimers();
  const read = vi.spyOn(client, "readJSON").mockResolvedValue({ id: 1 });
  open(new QueryClient());
  await act(async () => void (await vi.advanceTimersByTimeAsync(0)));
  const first = read.mock.calls.length;
  await act(async () => void (await vi.advanceTimersByTimeAsync(2000)));
  expect(read.mock.calls.length).toBe(first + 1);
  expect(read.mock.lastCall![0]).toBe("/api/v1/models/agents.host/1");
  vi.useRealTimers();
});

it("says a refusal once, in its own words", async () => {
  const words = "SHISO cannot read its signing key.";
  const queries = new QueryClient();
  vi.spyOn(client, "writeJSON").mockRejectedValue(
    new client.WriteError(409, { detail: words }),
  );
  open(queries, false);
  expect(await screen.findByText(new RegExp(words))).toBeTruthy();
  expect(screen.queryByText(/Could not save/)).toBeNull();
  // the app's own dialog for a failed write stays shut
  expect(queries.getMutationCache().getAll()[0].meta).toEqual({
    saysItsOwn: true,
  });
});

it("asks for the line once per opening, whatever is read again", async () => {
  vi.spyOn(services, "useServices").mockReturnValue({
    queryClient: new QueryClient(),
    startData: { csrf_token: "t" },
  } as unknown as ReturnType<typeof services.useServices>);
  const asked = vi
    .spyOn(client, "writeJSON")
    .mockResolvedValue({ command: "line", key: "KEY=" });
  const queries = new QueryClient();
  render(
    <QueryClientProvider client={queries}>
      <AllowOperationsDialog
        endpoint="/api/v1/models/agents.host/"
        record={{ id: 1 }}
        close={() => {}}
      />
    </QueryClientProvider>,
  );
  await screen.findByText("line");
  await act(async () => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
    await queries.invalidateQueries();
  });
  expect(asked).toHaveBeenCalledTimes(1);
  focusManager.setFocused(undefined);
});
