/** After a failed verb the window says whether it may have been done. */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { ApiError } from "../../api/client";
import ConfirmDialog from "./ConfirmDialog";

it.each([
  [502, "not known"],
  [503, "not known"],
  [504, "not known"],
  [520, "not known"],
  [524, "not known"],
  [500, "not done"],
  [403, "not done"],
])("says after a %i that it is %s", async (status, outcome) => {
  render(
    <ConfirmDialog
      words={{ title: "Reset sign-in?", subject: "amina", toast: "Done." }}
      label="Reset"
      sentence="It takes effect at once."
      destructive
      confirm={() => Promise.reject(new ApiError(status))}
      close={() => {}}
    />,
  );
  await userEvent.click(screen.getByRole("button", { name: "Reset" }));
  expect((await screen.findByRole("alert")).textContent).toBe(
    outcome === "not done"
      ? "This was not done."
      : "No answer came, so it is not known whether this was done.",
  );
});
