import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { registry } from "../../lib/registry";
import "./register";
import Preferences, { queries } from "../../components/actions/Preferences";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const INBOX = {
  key: "mail.menu_inbox",
  label: "Inbox",
  items: [
    {
      key: "mail.mail_notification_menu",
      label: "Inbox",
      route: "/notifications",
      action: {
        type: "window" as const,
        model: "mail.Notification",
        views: ["list"],
        parameters: {},
      },
    },
  ],
};

type Facts = {
  notification: "bell" | "email";
  has_email: boolean;
  can_send: boolean;
  note: string;
};

function setup(change: Partial<Facts> = {}, mail = true) {
  const facts: Facts = {
    notification: "bell",
    has_email: true,
    can_send: true,
    note: "Emails go to ann@example.com.",
    ...change,
  };
  const fetched = vi.fn(async (url: string) => {
    const path = String(url);
    const body = path.includes("/mail/preferences")
      ? facts
      : path.includes("trusted-browsers")
        ? {
            days: 30,
            browsers: [],
            two_step_on: false,
            two_step_required: false,
          }
        : path.includes("interface-preferences")
          ? { theme: "system", start_page: "attention", start_project: null }
          : { results: [] };
    return new Response(JSON.stringify(body));
  });
  vi.stubGlobal("fetch", fetched);
  const services = createServices({
    ...startData,
    navigation: {
      ...startData.navigation,
      apps: [...startData.navigation.apps, ...(mail ? [INBOX] : [])],
    },
  });
  services.data.write = vi.fn(async (_path, _method, body) => ({
    ...facts,
    ...(body as Partial<Facts>),
  })) as never;
  const asked = () =>
    fetched.mock.calls.filter(([url]) => String(url).includes("/mail/"));
  // The page's tabs live in the address, so it is drawn inside a router.
  const router = createRouter({
    routeTree: createRootRoute({ component: Preferences }),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  const draw = () =>
    render(
      <ServicesContext.Provider value={services}>
        <QueryClientProvider client={services.queryClient}>
          <RouterProvider router={router as never} />
        </QueryClientProvider>
      </ServicesContext.Provider>,
    );
  return { services, asked, draw, user: userEvent.setup() };
}

const radio = (name: string) => screen.findByRole("radio", { name });

it("shows the choice on the General tab, with its help", async () => {
  setup().draw();
  expect(((await radio("In SHISO")) as HTMLInputElement).checked).toBe(true);
  expect(((await radio("By email")) as HTMLInputElement).checked).toBe(false);
  expect(screen.getByRole("heading", { name: "Notifications" })).toBeTruthy();
  expect(
    screen.getByRole("button", { name: "Help: Notifications" }),
  ).toBeTruthy();
});

it("shows the address the server names, and what a person is told about", async () => {
  const { draw, user } = setup({ notification: "email" });
  draw();
  await radio("By email");
  expect(screen.getByText("Emails go to ann@example.com.")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Help: Notifications" }));
  const help = (await screen.findByRole("tooltip")).textContent;
  expect(help).toContain(
    "It appears in the bell and the inbox only if it cannot be sent.",
  );
  expect(help).toContain(
    "Creating a record or writing on it makes you follow it.",
  );
});

it("names no address while In SHISO is chosen", async () => {
  setup().draw();
  await radio("In SHISO");
  expect(screen.queryByText(/emails go to/i)).toBeNull();
});

it("saves a choice at once and says so", async () => {
  const { draw, services, user } = setup();
  const notify = vi.spyOn(services.notifications, "notify");
  draw();
  await user.click(await radio("By email"));
  expect(services.data.write).toHaveBeenCalledWith(
    "/api/v1/mail/preferences",
    "PATCH",
    { notification: "email" },
  );
  await waitFor(() =>
    expect(notify).toHaveBeenCalledWith("Preferences saved."),
  );
  expect(((await radio("By email")) as HTMLInputElement).checked).toBe(true);
  expect(screen.queryByText(/no outgoing mail server is active/i)).toBeNull();
});

it("says where notifications go while no mail server is active, and saves", async () => {
  const { draw, services, user } = setup({ can_send: false });
  draw();
  await radio("By email");
  expect(screen.queryByText(/no outgoing mail server is active/i)).toBeNull();
  await user.click(await radio("By email"));
  expect(
    await screen.findByText(
      /until there is one, notifications appear in the bell/i,
    ),
  ).toBeTruthy();
  expect(services.data.write).toHaveBeenCalled();
});

it("does not let a person without an address choose email, and says why", async () => {
  setup({ has_email: false, note: "Ask an administrator to add one." }).draw();
  expect(((await radio("By email")) as HTMLInputElement).disabled).toBe(true);
  expect(screen.getByText("Ask an administrator to add one.")).toBeTruthy();
});

it("is read before the page is shown", async () => {
  const { services, asked } = setup();
  await Promise.all(queries(services, services.queryClient));
  expect(asked()).toHaveLength(1);
});

it("is not there, and nothing is asked, without the module", async () => {
  const { services, asked, draw } = setup({}, false);
  await Promise.all(queries(services, services.queryClient));
  draw();
  await screen.findByLabelText("Start page");
  expect(screen.queryByRole("heading", { name: "Notifications" })).toBeNull();
  expect(asked()).toHaveLength(0);
});

it("leaves the page its other parts when a section cannot be loaded", async () => {
  registry
    .category("preferences")
    .add("test.menu_broken", () => Promise.reject(new Error("broken")));
  const { services, draw } = setup({}, false);
  services.navigation.apps.push({ ...INBOX, key: "test.menu_broken" });
  services.queryClient.setDefaultOptions({ queries: { retry: false } });
  await Promise.all(queries(services, services.queryClient));
  draw();
  expect(await screen.findByLabelText("Start page")).toBeTruthy();
});
