import { expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { ApiError } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import OperationDialog from "./OperationDialogs";

vi.mock("../../lib/error-routing", async (original) => {
  const actual = await original<typeof import("../../lib/error-routing")>();
  return { ...actual, reportError: vi.fn(actual.reportError) };
});

it("closes its window and reads again when the decision comes too late", async () => {
  const services = createServices(startData);
  const late = new ApiError(409, "This operation cannot be rejected.");
  services.data.write = vi.fn(async () => {
    throw late;
  }) as never;
  const read = vi.spyOn(services.queryClient, "invalidateQueries");
  const close = vi.fn();
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <OperationDialog
          verb="reject"
          record={{ id: "op-1", plan_revision: 2 }}
          close={close}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  const user = userEvent.setup();
  await user.type(
    await screen.findByRole("textbox", { name: /Reason/ }),
    "Wrong client",
  );
  await user.click(screen.getByRole("button", { name: "Reject" }));
  await waitFor(() => expect(close).toHaveBeenCalled());
  expect(reportError).toHaveBeenCalledWith(late, { fields: true });
  expect(read).toHaveBeenCalled();
});
