import { afterEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { dismiss, getNotifications } from "../../lib/notifications";
import { FieldValue } from "./Fields";
import "./CopyValue";

const node = {
  type: "field",
  key: "public_key",
  field: "public_key",
  label: "Public key",
  widget: "copy_clipboard",
};
const said = () => getNotifications().items.map((item) => item.message);
afterEach(() => getNotifications().items.forEach((item) => dismiss(item.id)));

it.each([
  [true, "Public key copied."],
  [false, "Could not copy. The public key is selected, copy it from there."],
])("copies the value and says what happened", async (works, message) => {
  const user = userEvent.setup();
  const write = vi
    .spyOn(navigator.clipboard, "writeText")
    .mockImplementation(() =>
      works ? Promise.resolve() : Promise.reject(new Error("refused")),
    );
  render(
    <FieldValue
      node={node}
      record={{ id: 1, public_key: "ssh-ed25519 AAAA shiso" }}
    />,
  );
  expect(screen.getByText("ssh-ed25519 AAAA shiso").tagName).toBe("CODE");
  await user.click(screen.getByRole("button", { name: "Copy" }));
  expect(write).toHaveBeenCalledWith("ssh-ed25519 AAAA shiso");
  await waitFor(() => expect(said()).toContain(message));
});
