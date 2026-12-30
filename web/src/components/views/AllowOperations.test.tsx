import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as client from "../../api/client";
import * as services from "../../lib/services";
import AllowOperationsDialog from "./AllowOperationsDialog";
import { installCommand } from "./AddServer";

const issued = { platform_url: "https://shiso.example.com", release_key: null };

afterEach(() => vi.restoreAllMocks());

it("puts SHISO's key into the install command, and never says yes itself", () => {
  const command = installCommand({ ...issued, approval_key: "KEY=" });
  expect(command).toContain(" --approval-key KEY=");
  expect(command).not.toContain("--allow-jobs");
  expect(installCommand({ ...issued, approval_key: "" })).not.toContain(
    "--approval-key",
  );
});

it("shows the line that allows operations and the key", async () => {
  vi.spyOn(services, "useServices").mockReturnValue({
    startData: { csrf_token: "t" },
  } as ReturnType<typeof services.useServices>);
  vi.spyOn(client, "writeJSON").mockResolvedValue({
    command: "sudo shiso-agent job allow server --approval-key KEY=",
    key: "KEY=",
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AllowOperationsDialog
        endpoint="/api/v1/models/agents.host/"
        record={{ id: 1 }}
        close={() => {}}
      />
    </QueryClientProvider>,
  );
  expect(
    await screen.findByText(
      "sudo shiso-agent job allow server --approval-key KEY=",
    ),
  ).toBeTruthy();
  expect(screen.getByText("KEY=")).toBeTruthy();
});
