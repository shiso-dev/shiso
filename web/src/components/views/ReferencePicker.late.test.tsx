/** A link such as /projects/new?client=3 brings the number only: the name is read, and may be late. */
import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import ReferencePicker from "./ReferencePicker";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";

afterEach(() => vi.unstubAllGlobals());

/** The picker holds record 3; the function lets its name arrive. */
function mount() {
  let arrive = () => {};
  const late = new Promise<void>((done) => (arrive = done));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      if (!new URL(input.toString()).pathname.endsWith("/3"))
        return new Response(JSON.stringify({ count: 0, results: [] }));
      await late;
      return new Response(JSON.stringify({ id: 3, name: "Acme" }));
    }),
  );
  render(
    <ServicesContext.Provider value={createServices(startData)}>
      <QueryClientProvider client={new QueryClient()}>
        <ReferencePicker
          id="client"
          label="Client"
          endpoint="/api/v1/models/tenancy.client/"
          value="3"
          onChange={() => {}}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return arrive;
}
const box = () => screen.getByRole<HTMLInputElement>("combobox");

it("shows the name when it arrives", async () => {
  mount()();
  await vi.waitFor(() => expect(box().value).toBe("Acme"));
});

it("keeps what was typed before the name arrived, and Escape puts the name there", async () => {
  const user = userEvent.setup();
  const arrive = mount();
  await user.type(box(), "Bet");
  arrive();
  await new Promise((done) => setTimeout(done, 100));
  expect(box().value).toBe("Bet");
  await user.keyboard("{Escape}{Escape}");
  expect(box().value).toBe("Acme");
});
