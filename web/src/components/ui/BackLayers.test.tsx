import { useState } from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  createBrowserHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { makeRouter as appRouter } from "../../router";
import { useBackLayer } from "./Popover";

// router.tsx adds this listener before the router's own; the test router needs the same order
window.addEventListener("popstate", (event) => window.layerPop?.(event), true);

const settle = () => act(() => new Promise((done) => setTimeout(done, 60)));
let loads = 0;
let layers: Record<string, { open: boolean; guard: () => boolean }> = {};
let rerender: () => void = () => {};

/** One layer: open while `layers[name].open`; Back runs its guard like a close button would. */
function Layer({ name }: { name: string }) {
  useBackLayer(() => {
    if (layers[name].guard()) {
      layers[name].open = false;
      rerender();
    }
  });
  return <div role="dialog" aria-label={name} />;
}
function Harness() {
  const [, set] = useState(0);
  rerender = () => set((n) => n + 1);
  return (
    <>
      {Object.keys(layers)
        .filter((name) => layers[name].open)
        .map((name) => (
          <Layer key={name} name={name} />
        ))}
      <Outlet />
    </>
  );
}
const wait = () => new Promise((done) => setTimeout(done, 60));
const open = async (name: string, guard = () => true) => {
  act(() => {
    layers[name] = { open: true, guard };
    rerender();
  });
  await wait();
};
const close = async (name: string) => {
  act(() => {
    layers[name].open = false;
    rerender();
  });
  await wait();
};
const back = async () => {
  window.history.back();
  await settle();
};
const dialogs = () => screen.queryAllByRole("dialog").map((d) => d.ariaLabel);

let router: ReturnType<typeof makeRouter>;
function makeRouter() {
  const root = createRootRoute({ component: Harness });
  const page = (path: string) =>
    createRoute({
      getParentRoute: () => root,
      path,
      loader: () => void (loads += 1),
      component: () => <p>{path}</p>,
    });
  return createRouter({
    routeTree: root.addChildren([page("/"), page("/a"), page("/b")]),
    history: createBrowserHistory(),
  });
}

beforeEach(async () => {
  (await import("../../lib/back-layers")).resetBackLayers();
  layers = {};
  loads = 0;
  window.history.replaceState(null, "", "/");
  router = makeRouter();
  render(<RouterProvider router={router} />);
  await router.navigate({ to: "/a" });
  await router.navigate({ to: "/b" });
  await settle();
  loads = 0;
});
afterEach(() => cleanup());

const here = () => router.history.location.pathname;

it("opening a layer adds one entry on the same URL and runs no loader", async () => {
  const length = window.history.length;
  await open("menu");
  expect(window.history.length).toBe(length + 1);
  expect(window.location.pathname).toBe("/b");
  expect(loads).toBe(0);
});

it("Back closes the top layer only, and runs no route match or loader", async () => {
  let heard = 0;
  router.history.subscribe(() => (heard += 1));
  await open("dialog");
  await open("menu");
  await back();
  expect(dialogs()).toEqual(["dialog"]);
  await back();
  expect(dialogs()).toEqual([]);
  expect(here()).toBe("/b");
  expect(loads).toBe(0);
  expect(heard).toBe(0); // the router never heard of either Back
  await back();
  expect(here()).toBe("/a");
});

it("closing another way removes the entry: the next Back leaves the page", async () => {
  await open("menu");
  await close("menu");
  await back();
  expect(here()).toBe("/a");
});

it("a page load waits for the pop, and a layer that closes later does not cancel it", async () => {
  await open("dialog");
  await open("menu");
  const go = vi.spyOn(History.prototype, "go");
  const entry: unknown[] = [];
  window.layerLeave!(() => entry.push(window.history.state?.__layer));
  await close("menu");
  expect(entry).toEqual([undefined]);
  expect(go).toHaveBeenCalledTimes(1);
  await close("dialog");
  expect(go).toHaveBeenCalledTimes(1);
  go.mockRestore();
});

it("a layer closed before the engine has loaded never touches the history", async () => {
  const length = window.history.length;
  const go = vi.spyOn(History.prototype, "go");
  act(() => {
    layers.menu = { open: true, guard: () => true };
    rerender();
  });
  await close("menu"); // the engine's import has not answered yet
  expect(window.history.length).toBe(length);
  expect(go).not.toHaveBeenCalled();
  go.mockRestore();
});

it("a form that loads a page is sent once the pop is over", async () => {
  await open("menu");
  const form = document.body.appendChild(document.createElement("form"));
  const sent: unknown[] = [];
  const send = (event: Event) => {
    if (event.defaultPrevented) return;
    event.preventDefault(); // jsdom loads no pages
    sent.push(window.history.state?.__layer);
  };
  window.addEventListener("submit", send);
  form.requestSubmit();
  expect(sent).toEqual([]);
  await close("menu");
  expect(sent).toEqual([undefined]);
  window.removeEventListener("submit", send);
  form.remove();
});

it("Forward does not reopen a closed layer", async () => {
  await open("menu");
  await back();
  window.history.forward();
  await settle();
  expect(dialogs()).toEqual([]);
  expect(here()).toBe("/b");
  await back();
  expect(here()).toBe("/a");
});

it("a layer closed by a navigation does not undo it", async () => {
  await open("menu");
  await act(async () => {
    await router.navigate({ to: "/a" });
    layers.menu.open = false;
    rerender();
  });
  await settle();
  expect(here()).toBe("/a");
  expect(window.location.pathname).toBe("/a");
  await back();
  expect(here()).toBe("/b");
});

it("a layer with unsaved changes asks again on every Back until it is left", async () => {
  const guard = vi.fn(() => false);
  await open("form", guard);
  await back();
  expect(guard).toHaveBeenCalledTimes(1);
  expect(dialogs()).toEqual(["form"]);
  await back();
  expect(guard).toHaveBeenCalledTimes(2);
  expect(dialogs()).toEqual(["form"]);
  guard.mockReturnValue(true);
  await back();
  expect(dialogs()).toEqual([]);
  expect(here()).toBe("/b");
  await back();
  expect(here()).toBe("/a");
});

it("a layer entry left over from a reload never costs the page before it", async () => {
  // A dialog was open when the page reloaded: its entry (marked by the engine) is still there.
  window.history.pushState(
    { ...window.history.state, __layer: true },
    "",
    window.location.href,
  );
  await open("menu");
  await close("menu");
  await back(); // onto the page's own entry: nothing to close, the page stays
  expect(here()).toBe("/b");
  await back();
  expect(here()).toBe("/a");
  expect(window.location.pathname).toBe("/a");
});

it("Forward onto a closed layer's entry bounces back every time", async () => {
  await open("menu");
  await back();
  for (let n = 0; n < 2; n++) {
    window.history.forward();
    await settle();
  }
  await back();
  expect(here()).toBe("/a");
});

/** Holds every history.go until `arrive`, so what happens before its popstate is certain. */
function holdPops() {
  const real = History.prototype.go;
  const held: number[] = [];
  const spy = vi
    .spyOn(History.prototype, "go")
    .mockImplementation((n) => void held.push(n!));
  return async () => {
    spy.mockRestore();
    held.forEach((n) => real.call(window.history, n));
    await settle();
  };
}
const marked = () => Boolean(window.history.state?.__layer);

it("a navigation during the pop of one layer waits until no spare entry is left", async () => {
  await open("dialog");
  await open("menu");
  const arrive = holdPops();
  await close("menu"); // its pop is under way
  act(() => router.history.push("/a"));
  await arrive();
  await close("dialog");
  expect([here(), window.location.pathname, marked()]).toEqual([
    "/a",
    "/a",
    false,
  ]);
  await back();
  expect(here()).toBe("/b");
});

it("a navigation in the same task as the opening leaves no spare entry behind", async () => {
  await act(async () => {
    layers.menu = { open: true, guard: () => true };
    const { addLayer } = await import("../../lib/back-layers");
    const remove = addLayer({ current: () => {} }, router.history);
    router.history.push("/a");
    await wait();
    remove();
  });
  await close("menu");
  await settle();
  expect([here(), window.location.pathname, marked()]).toEqual([
    "/a",
    "/a",
    false,
  ]);
  await back();
  expect(here()).toBe("/b");
});

it("Back then Forward with two layers open ends with one entry for the one left", async () => {
  await open("dialog");
  await open("menu");
  await back();
  window.history.forward();
  await settle();
  await close("dialog");
  expect(marked()).toBe(false);
  await back();
  expect(here()).toBe("/a");
});

it("a reload with layers open leaves their entries at once", async () => {
  // What a reload keeps: the state of the entry the page stood on, here under two layers.
  for (const depth of [1, 2])
    window.history.pushState(
      { ...window.history.state, __layer: depth },
      "",
      window.location.href,
    );
  appRouter();
  await settle();
  expect(marked()).toBe(false);
  await back();
  expect(window.location.pathname).toBe("/a");
});

it("a reload keeps the address the page was on, replaced under a layer", async () => {
  window.history.pushState(
    { ...window.history.state, __layer: 1 },
    "",
    "/b?x=1",
  );
  appRouter();
  await settle();
  expect([window.location.search, marked()]).toEqual(["?x=1", false]);
});
