import { expect, it } from "vitest";
import { opensAtTop, trackArrival } from "./navigation";

let act = (type: string): void => void type;
trackArrival({
  subscribe: (cb) => (act = (type) => cb({ action: { type } })),
});

const page = (pathname: string, searchStr = "", hash = "tab=health") => ({
  pathname,
  searchStr,
  hash,
});

it("opens another page with a tab in its address at the top", () => {
  act("PUSH");
  expect(opensAtTop(page("/hosts"), page("/hosts/1"))).toBe(true);
  expect(opensAtTop(page("/a", "?child=1"), page("/a", "?child=2"))).toBe(true);
});

it("leaves a return, a reload, a chosen tab and another mark alone", () => {
  act("REPLACE");
  expect(
    opensAtTop(page("/hosts/1", "", "tab=a"), page("/hosts/1", "", "tab=b")),
  ).toBe(false);
  expect(opensAtTop(undefined, page("/hosts/1"))).toBe(false);
  expect(opensAtTop(page("/hosts"), page("/hosts/1", "", "field=name"))).toBe(
    false,
  );
  for (const type of ["BACK", "FORWARD", "GO"]) {
    act(type);
    expect(opensAtTop(page("/hosts"), page("/hosts/1"))).toBe(false);
  }
});
