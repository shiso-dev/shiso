import { expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import type { ModelConfig, RecordData } from "../../lib/view-types";
import ModuleDialog from "./ModuleDialog";

const endpoint = "/api/v1/models/modules.module/";
const record = {
  id: 7,
  name: "reports",
  actions: { install: { allowed: true } },
  install_plan: ["reports"],
  security_changes: [{ group: "Projects", change: "Read all reports" }],
  files_digest: "abc",
} as unknown as RecordData;

function show(shown: RecordData, services = createServices(startData)) {
  const close = vi.fn();
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <ModuleDialog
          verb="install"
          sentence=""
          config={{ endpoint } as ModelConfig}
          record={shown}
          close={close}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return close;
}

it("says that an add-on can do more than is shown, also when it shows nothing", () => {
  show({ ...record, security_changes: [] });
  expect(screen.queryByText("Needs your confirmation")).toBeNull();
  expect(screen.getByText(/can do more than is shown here/)).toBeTruthy();
});

it("shows what the add-on asks for, sends which files that came from, and reads them again when refused", async () => {
  const fetched = vi.fn<typeof fetch>(() =>
    Promise.resolve(
      new Response(JSON.stringify({ detail: "The files changed." }), {
        status: 409,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
  vi.stubGlobal("fetch", fetched);
  const services = createServices(startData);
  const again = vi.spyOn(services.queryClient, "invalidateQueries");
  const close = show(record, services);
  expect(screen.getByText("Needs your confirmation")).toBeTruthy();
  expect(screen.getByText("Read all reports")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Install" }));
  await waitFor(() =>
    expect(again).toHaveBeenCalledWith({
      queryKey: ["record", endpoint, "7"],
    }),
  );
  expect(fetched.mock.calls[0][1]?.body).toBe('{"files_digest":"abc"}');
  expect(close).not.toHaveBeenCalled();
});
