import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { exactTime } from "../../lib/local-time";
import PreferencesSecurity from "./PreferencesSecurity";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const session = (id: number, label: string, current = false) => ({
  id,
  label,
  ip: `198.51.100.${id}`,
  created_at: "2026-12-01T08:30:00Z",
  last_seen_at: "2026-12-31T14:05:00Z",
  current,
});
const browser = (id: number, label: string, current = false) => ({
  id,
  label,
  created_at: "2026-11-01T10:00:00Z",
  last_used_at: "2026-11-03T10:00:00Z",
  expires_at: "2026-12-01T10:00:00Z",
  current,
});

function setup({
  sessions = [session(3, "Chrome on Windows", true), session(4, "Firefox")],
  browsers = [browser(7, "Chrome on Windows", true), browser(8, "Safari")],
  answer,
  on = true,
}: {
  sessions?: ReturnType<typeof session>[];
  browsers?: ReturnType<typeof browser>[];
  answer?: () => Response;
  on?: boolean;
} = {}) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (String(url).includes("session/sessions"))
        return answer ? answer() : Response.json({ sessions });
      return Response.json({
        days: 30,
        browsers,
        two_step_on: on,
        two_step_required: false,
      });
    }),
  );
  const services = createServices(startData);
  const sent = vi.fn(() => new Promise<never>(() => {}));
  services.data.write = sent as never;
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <PreferencesSecurity />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { services, sent, user: userEvent.setup() };
}

const table = async (name: string) =>
  within(await screen.findByRole("region", { name }));

it("says when each session signed in, and calls the address an IP address", async () => {
  setup();
  const list = await table("Sessions list");
  expect(
    list.getAllByRole("columnheader").map((head) => head.textContent),
  ).toEqual(["Browser", "IP address", "Signed in", "Last seen", "Sign out"]);
  expect(
    list.getAllByText(exactTime(new Date("2026-12-01T08:30:00Z"))),
  ).toHaveLength(2);
});

it("draws This browser as the badge This session is", async () => {
  setup();
  const badge = async (words: string) =>
    (await screen.findByText(words)).parentElement!;
  const session = await badge("This session");
  const trusted = await badge("This browser");
  expect(trusted.className).toBe(session.className);
  expect(trusted.querySelector("svg")).toBeTruthy();
  // the badge itself stands after the name, with nothing around it
  expect(trusted.parentElement!.tagName).toBe("TD");
  expect(session.parentElement!.tagName).toBe("TD");
});

it("explains at Sessions what signing out leaves", async () => {
  setup();
  await table("Sessions list");
  expect(screen.getByRole("button", { name: "Help: Sessions" })).toBeTruthy();
});

it("says nothing of a code where two-step sign-in is off", async () => {
  setup({ on: false });
  await table("Sessions list");
  await screen.findByText("Your authenticator app is off.");
  expect(screen.queryByRole("button", { name: "Help: Sessions" })).toBeNull();
});

it("lets a long address break after a colon", async () => {
  const ip = "2001:db8:85a3:1234:5678:8a2e:370:7334";
  setup({ sessions: [{ ...session(3, "Chrome", true), ip }] });
  await table("Sessions list");
  const cell = screen.getByText("Chrome").closest("tr")!.cells[1];
  expect(cell.textContent).toBe(`IP address${ip}`);
  expect(cell.querySelectorAll("wbr")).toHaveLength(7);
});

it("says in one sentence that no browser is trusted", async () => {
  setup({ browsers: [] });
  expect(
    await screen.findByText(
      "No trusted browsers. Tick Trust this browser when you enter your code, and it is not asked for there for 30 days.",
    ),
  ).toBeTruthy();
  expect(screen.queryByText(/skip the code/)).toBeNull();
});

it.each(["Forget Safari", "Forget all"])(
  "%s shows that it works and sends nothing on a second press",
  async (name) => {
    const { sent, user } = setup();
    const button = await screen.findByRole("button", { name });
    await user.click(button);
    await waitFor(() =>
      expect(button.getAttribute("aria-disabled")).toBe("true"),
    );
    await user.click(button);
    expect(sent).toHaveBeenCalledTimes(1);
  },
);

it("says above the older rows that the list could not be read again", async () => {
  let fail = false;
  const { services } = setup({
    answer: () =>
      fail
        ? Response.json({ detail: "It did not work." }, { status: 500 })
        : Response.json({ sessions: [session(4, "Firefox")] }),
  });
  await table("Sessions list");
  fail = true;
  await services.queryClient.refetchQueries({ queryKey: ["own-sessions"] });
  const alert = await screen.findByRole("alert");
  const list = screen.getByRole("region", { name: "Sessions list" });
  expect(alert.compareDocumentPosition(list)).toBe(
    Node.DOCUMENT_POSITION_FOLLOWING,
  );
  expect(within(list).getByText("Firefox")).toBeTruthy();
});

it("does not say that nobody is signed in when the answer has no sessions", async () => {
  setup({ answer: () => Response.json({}) });
  expect(
    await screen.findByText(
      "Your sessions could not be read. Reload the page.",
    ),
  ).toBeTruthy();
});
