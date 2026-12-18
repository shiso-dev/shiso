import type { RouterHistory } from "@tanstack/history";

/**
 * Feature 12: every open dialog, sheet, menu and popover is a layer, and the phone back gesture
 * (browser Back at every width) closes the top one instead of leaving the page.
 *
 * Each open layer owns one extra history entry on the same URL. The entries are made with
 * `History.prototype.pushState`, which TanStack's history does not patch (it patches the
 * instance), and a `popstate` listener (added in router.tsx before the router's own) stops the event before the router's own, so
 * a layer Back runs no route match, loader or view transition. The entry count always follows the
 * layer count: closing any other way (Escape, button, swipe) pops the spare entry, and a layer
 * that stays open after Back (a dirty form answered "Stay") gets its entry back. A navigation
 * (`router.history.push`) first pops the spare entries, so it never sits above one and Back
 * from it never lands on a dead entry.
 */
type Layer = { back: () => void };
const layers: Layer[] = [];
const proto = History.prototype;
let entries = 0; // spare entries behind the current one
let pending = 0; // entries a history.go(-n) is popping
let afterPop: (() => void)[] = [];
let queued = false;
let router: RouterHistory | undefined;

function sync() {
  queued = false;
  if (pending) return;
  for (; entries < layers.length; entries++)
    proto.pushState.call(
      history,
      { ...history.state, __layer: true },
      "",
      location.href,
    );
  if (entries > layers.length) {
    pending = entries - layers.length;
    history.go(-pending);
  }
}
const schedule = () => {
  if (!queued) {
    queued = true;
    queueMicrotask(sync);
  }
};

// A swallowed pop can land on an entry the router replaced since: write its view of the page back
// (keeping the entry's own mark: after a reload the router may have read its state from a layer entry).
function resync() {
  const at = router?.location;
  if (at)
    proto.replaceState.call(
      history,
      { ...at.state, __layer: history.state?.__layer },
      "",
      at.href,
    );
}

function onPop(event: PopStateEvent) {
  if (
    !pending &&
    history.state?.__TSR_index !== router?.location.state.__TSR_index
  )
    return;
  event.stopImmediatePropagation();
  if (pending) {
    entries -= pending;
    pending = 0;
  } else if (entries) {
    entries -= 1;
    layers.at(-1)?.back();
  } else if (history.state?.__layer) entries = 1; // Forward onto a closed layer's entry, or one left by a reload: sync pops it
  // else: Back from a layer entry left by a reload onto the page's own entry. Nothing to close.
  resync();
  const run = afterPop;
  afterPop = [];
  run.forEach((task) => task());
  schedule();
}

function attach(history?: RouterHistory) {
  window.layerPop = onPop;
  if (!history || router) return;
  router = history;
  const push = history.push;
  history.push = (...args) => {
    if (!entries) return push(...args);
    afterPop.push(() => push(...args));
    if (!pending) {
      pending = entries;
      window.history.go(-entries);
    }
  };
}

/** Registers a layer; the returned function removes it. */
export function addLayer(
  latest: { current: () => void },
  history?: RouterHistory,
) {
  attach(history);
  const layer = { back: () => latest.current() };
  layers.push(layer);
  schedule();
  return () => {
    layers.splice(layers.indexOf(layer), 1);
    schedule();
  };
}

/** Tests only: a router per test needs a fresh start. */
export function resetBackLayers() {
  window.layerPop = undefined;
  layers.length = entries = pending = 0;
  afterPop = [];
  router = undefined;
}
