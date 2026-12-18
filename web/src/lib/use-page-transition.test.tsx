import { afterEach, expect, it, vi } from "vitest";
import type { AnyRouter } from "@tanstack/react-router";
import { installPageTransition, shouldFade } from "./use-page-transition";

it("fades only a pointer drill-in or context change, pushed or replaced", () => {
  expect(shouldFade("drill-in", true, "PUSH", false)).toBe(true);
  expect(shouldFade("context", true, "REPLACE", false)).toBe(true);
});
it("keeps keyboard, paging, breadcrumb, menu, history and reduced-motion changes instant", () => {
  expect(shouldFade("menu", true, "PUSH", false)).toBe(false);
  expect(shouldFade("breadcrumb", true, "PUSH", false)).toBe(false);
  expect(shouldFade("drill-in", false, "PUSH", false)).toBe(false);
  expect(shouldFade("drill-in", undefined, "PUSH", false)).toBe(false);
  expect(shouldFade("drill-in", true, "PUSH", true)).toBe(false);
  expect(shouldFade("drill-in", true, "BACK", false)).toBe(false);
  expect(shouldFade("drill-in", true, "FORWARD", false)).toBe(false);
});

type Notify = (event: {
  location: { href: string; state: Record<string, unknown> };
  action: { type: string };
}) => void;
function fakeRouter() {
  let notify: Notify = () => {};
  const router = {
    shouldViewTransition: undefined as boolean | undefined,
    history: {
      location: { href: "/a" },
      subscribe: (callback: Notify) => (notify = callback),
    },
  };
  installPageTransition(router as unknown as AnyRouter);
  return { router, go: notify };
}
afterEach(() => vi.unstubAllGlobals());
function motion(reduce: boolean) {
  vi.stubGlobal("matchMedia", () => ({ matches: reduce }));
}
const drill = { navigationKind: "drill-in", pointer: true };

it("sets a view transition for a pointer drill-in and not for a state-only change", () => {
  motion(false);
  const { router, go } = fakeRouter();
  go({ location: { href: "/b", state: drill }, action: { type: "PUSH" } });
  expect(router.shouldViewTransition).toBe(true);
  go({ location: { href: "/b", state: drill }, action: { type: "REPLACE" } });
  expect(router.shouldViewTransition).toBe(false);
});
it("does not start one for the keyboard, history traversal or reduced motion", () => {
  motion(false);
  const { router, go } = fakeRouter();
  go({
    location: { href: "/b", state: { ...drill, pointer: false } },
    action: { type: "PUSH" },
  });
  expect(router.shouldViewTransition).toBe(false);
  go({ location: { href: "/c", state: drill }, action: { type: "BACK" } });
  expect(router.shouldViewTransition).toBe(false);
  motion(true);
  go({ location: { href: "/d", state: drill }, action: { type: "PUSH" } });
  expect(router.shouldViewTransition).toBe(false);
});
