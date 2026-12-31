import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import ReferencePicker from "./ReferencePicker";

vi.mock("../../api/client", async (original) => ({
  ...(await original<object>()),
  readJSON: async () => ({
    count: 1,
    results: [{ id: 1, display_name: "Ayesha Khan" }],
  }),
}));

it("offers people by the name that is shown for them", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ReferencePicker
        id="owner"
        label="Owner"
        endpoint="/api/v1/models/accounts.user/"
        value={null}
        onChange={() => undefined}
      />
    </QueryClientProvider>,
  );
  await userEvent.click(screen.getByRole("combobox", { name: "Owner" }));
  expect(
    await screen.findByRole("option", { name: "Ayesha Khan" }),
  ).toBeTruthy();
});
