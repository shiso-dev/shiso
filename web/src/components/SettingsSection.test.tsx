import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { expect, it } from "vitest";
import { App } from "../App";
import { startData } from "../test-data";
import { makeRouter } from "../router";

it("Settings tabs follow the trimmed tree, navigate with arrows and retain each URL", async () => {
  const history = createMemoryHistory({ initialEntries: ["/access"] });
  const data = {
    ...startData,
    navigation: {
      ...startData.navigation,
      apps: [
        ...startData.navigation.apps,
        {
          key: "base.menu_settings",
          label: "Settings",
          items: [
            {
              key: "access",
              label: "People and access",
              route: "/access",
              action: {
                type: "window" as const,
                model: "accounts.Grant",
                views: ["list"],
                parameters: {},
              },
            },
            {
              key: "future",
              label: "Future settings",
              route: "/hosts",
              action: {
                type: "window" as const,
                model: "agents.Host",
                views: ["list"],
                parameters: {},
              },
            },
          ],
        },
      ],
    },
  };
  const user = userEvent.setup();
  const router = makeRouter(history);
  render(<App startData={data} router={router} />);
  const access = await screen.findByRole("tab", { name: "People and access" });
  expect(access.getAttribute("aria-selected")).toBe("true");
  access.focus();
  await user.keyboard("{ArrowRight}");
  await waitFor(() => expect(history.location.pathname).toBe("/hosts"));
  expect(
    screen
      .getByRole("tab", { name: "Future settings" })
      .getAttribute("aria-selected"),
  ).toBe("true");
  await user.keyboard("{ArrowLeft}");
  await waitFor(() => expect(history.location.pathname).toBe("/access"));
  expect(access.getAttribute("aria-selected")).toBe("true");
  await router.navigate({ to: "/settings" });
  await waitFor(() => expect(history.location.pathname).toBe("/access"));
  history.back();
  await waitFor(() => expect(history.location.pathname).toBe("/access"));
  history.back();
  await waitFor(() => expect(history.location.pathname).toBe("/hosts"));
});
