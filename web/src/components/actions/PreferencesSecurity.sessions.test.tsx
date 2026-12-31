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
import PreferencesSecurity from "./PreferencesSecurity";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const row = (id: number, label: string, seen: string, current = false) => ({
  id,
  label,
  ip: `198.51.100.${id}`,
  created_at: "2026-12-01T10:00:00Z",
  last_seen_at: seen,
  current,
});
const HERE = row(3, "Chrome on Windows", "2026-12-31T14:05:00Z", true);
const LAPTOP = row(4, "Firefox on Linux", "2026-12-30T09:07:00Z");
const PHONE = row(5, "Safari on iPhone", "2026-12-29T08:00:00Z");

function setup(write: () => Promise<unknown> = async () => null) {
  let rows = [HERE, LAPTOP, PHONE];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        String(url).includes("session/sessions")
          ? { sessions: rows }
          : {
              days: 30,
              browsers: [],
              two_step_on: true,
              two_step_required: false,
            },
      ),
    ),
  );
  const services = createServices(startData);
  const sent = vi.fn(async (path: string) => {
    const answer = await write();
    rows = rows.filter((one) => !path.endsWith(`/${one.id}`));
    return answer;
  });
  services.data.write = sent as never;
  const notify = vi.spyOn(services.notifications, "notify");
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <PreferencesSecurity />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { sent, notify, user: userEvent.setup() };
}

const rowOf = (label: string) =>
  screen.getByText(label).closest("tr") as HTMLElement;
const signOut = (label: string) =>
  screen.findByRole("button", { name: `Sign out ${label}` });

it("stands between Two-step sign-in and Trusted browsers, each with its heading", async () => {
  setup();
  await signOut("Firefox on Linux");
  await screen.findByRole("heading", { name: "Trusted browsers" });
  expect(
    screen.getAllByRole("heading").map((heading) => heading.textContent),
  ).toEqual(["Two-step sign-in", "Sessions", "Trusted browsers"]);
});

it("keeps the server's order and shows each last visit with its time", async () => {
  setup();
  await signOut("Firefox on Linux");
  const rows = within(rowOf("Firefox on Linux").closest("tbody")!).getAllByRole(
    "row",
  );
  [HERE, LAPTOP, PHONE].forEach((one, index) => {
    expect(rows[index].textContent).toContain(one.label);
    expect(rows[index].textContent).toContain(
      new Date(one.last_seen_at).toLocaleString("en-GB", {
        dateStyle: "medium",
        timeStyle: "short",
      }),
    );
  });
});

it("marks this session and offers no Sign out on it", async () => {
  setup();
  await signOut("Firefox on Linux");
  const here = rowOf("Chrome on Windows");
  expect(within(here).getByText("This session")).toBeTruthy();
  expect(within(here).queryByRole("button")).toBeNull();
  expect(screen.getAllByText("This session")).toHaveLength(1);
});

it("takes the row away once the session has ended", async () => {
  const { user } = setup();
  await user.click(await signOut("Firefox on Linux"));
  await waitFor(() =>
    expect(screen.queryByText("Firefox on Linux")).toBeNull(),
  );
  expect(screen.getByText("Safari on iPhone")).toBeTruthy();
});

it("shows that it works and sends nothing on a second press", async () => {
  const { sent, user } = setup(() => new Promise(() => {}));
  const button = await signOut("Firefox on Linux");
  await user.click(button);
  await waitFor(() =>
    expect(button.getAttribute("aria-disabled")).toBe("true"),
  );
  await user.click(button);
  expect(sent).toHaveBeenCalledTimes(1);
});

it("keeps the row when the session could not be ended", async () => {
  const { sent, notify, user } = setup(async () => {
    throw new Error("refused");
  });
  await user.click(await signOut("Firefox on Linux"));
  await waitFor(() => expect(sent).toHaveBeenCalled());
  expect(screen.getByText("Firefox on Linux")).toBeTruthy();
  expect(notify).not.toHaveBeenCalledWith(
    expect.stringContaining("signed out"),
  );
  await user.click(await signOut("Firefox on Linux"));
  await waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
});
