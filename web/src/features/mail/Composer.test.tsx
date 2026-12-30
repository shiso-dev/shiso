/** A note is sent while the person already goes on: the focus is theirs. */
import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createIntent } from "../../lib/intent";
import { createServices, ServicesContext } from "../../lib/services";
import { startData } from "../../test-data";
import { Composer } from "./Composer";

afterEach(() => vi.unstubAllGlobals());

/** Sends a note; the function lets the server answer. */
async function send(sent: () => void) {
  let answer = () => {};
  const late = new Promise<void>((done) => (answer = done));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      await late;
      return new Response("{}", { status: 201 });
    }),
  );
  render(
    <ServicesContext.Provider value={createServices(startData)}>
      <QueryClientProvider client={new QueryClient()}>
        <input aria-label="Role" />
        <Composer
          path="/api/v1/mail/threads/tenancy.client/1/"
          draft={{
            kind: "note",
            open: true,
            body: "Called them",
            files: [],
            people: [],
            intent: createIntent(),
          }}
          setDraft={() => {}}
          attach={() => {}}
          autoFocus
          sent={sent}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  await userEvent.click(screen.getByRole("button", { name: /^(Log|Send)/ }));
  return answer;
}
const settled = () => new Promise((done) => setTimeout(done, 100));

it("gives the focus back to the button when the note is sent", async () => {
  const sent = vi.fn();
  (await send(sent))();
  await vi.waitFor(() => expect(sent).toHaveBeenCalled());
});

it("but leaves a person who writes in another field by then", async () => {
  const sent = vi.fn();
  const answer = await send(sent);
  await userEvent.type(screen.getByLabelText("Role"), "Finance ");
  answer();
  await settled();
  expect(sent).not.toHaveBeenCalled();
});
