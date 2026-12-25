/** A condition on a record field sends what the server reads there: the record's number. */
import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CustomFilter } from "./CustomFilter";

vi.mock("./ReferencePicker", () => ({
  default: ({
    of,
    onChange,
  }: {
    of?: string;
    onChange: (value: string) => void;
  }) => <button onClick={() => onChange("7")}>Pick {of}</button>,
}));

it.each([
  ["=", "integer", 7],
  ["in", "integer", [7]],
  ["=", "uuid", "7"],
])("sends %s of a %s link as the server reads it", async (op, type, sent) => {
  const apply = vi.fn();
  render(
    <CustomFilter
      fields={[
        {
          key: "client",
          label: "Client",
          type,
          operators: [op],
          choices: [],
          suggestions: [],
          endpoint: "/api/v1/models/tenancy.client/",
        } as never,
      ]}
      apply={apply}
    />,
  );
  // the window that "Search more…" opens is named after what is searched
  await userEvent.click(
    await screen.findByRole("button", { name: "Pick Client" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Apply filter" }));
  expect(apply).toHaveBeenCalledWith(["client", op, sent]);
});
