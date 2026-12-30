import { afterEach, expect, it, vi } from "vitest";
import { dismiss, getNotifications } from "./notifications";
import { copyText } from "./copy";

const said = () => getNotifications().items.map((item) => item.message);
afterEach(() => {
  getNotifications().items.forEach((item) => dismiss(item.id));
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});
const refusing = () => Promise.reject(new Error("refused"));

it("writes the value and says nothing", async () => {
  const writeText = vi.fn(() => Promise.resolve());
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  expect(await copyText("abc", null, "key")).toBe(true);
  expect(writeText).toHaveBeenCalledWith("abc");
  expect(said()).toEqual([]);
});

it.each([
  ["missing", {}],
  ["refusing", { clipboard: { writeText: refusing } }],
])("selects a field's value when the clipboard is %s", async (_, navigator) => {
  vi.stubGlobal("navigator", navigator);
  document.body.innerHTML = '<input readonly value="abc">';
  const input = document.querySelector("input")!;
  expect(await copyText("abc", input, "link")).toBe(false);
  expect(document.activeElement).toBe(input);
  expect([input.selectionStart, input.selectionEnd]).toEqual([0, 3]);
  expect(said()).toEqual([
    "Could not copy. The link is selected, copy it from there.",
  ]);
});

it("selects the words of anything else", async () => {
  vi.stubGlobal("navigator", {});
  document.body.innerHTML = "<code>ssh-ed25519 AAAA</code>";
  const code = document.querySelector("code")!;
  await copyText("ssh-ed25519 AAAA", code, "public key");
  expect(window.getSelection()!.toString()).toBe("ssh-ed25519 AAAA");
  expect(said()).toEqual([
    "Could not copy. The public key is selected, copy it from there.",
  ]);
});

it("asks to select it where nothing could be selected", async () => {
  vi.stubGlobal("navigator", {});
  await copyText("abc", () => null, "token");
  expect(said()).toEqual(["Could not copy. Select the token and copy it."]);
});
