import { useLayoutEffect, useSyncExternalStore, type RefObject } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { readJSON } from "../../api/client";
import type { components } from "../../api/schema";
import { refetching } from "../../lib/background";
import { writable } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import { useShortcut } from "../../lib/shortcuts";

type Schemas = components["schemas"];
export type Entry = Schemas["Message"];
export type Person = Schemas["ChatterPerson"];
export type Attached = Schemas["Attachment"];
export type PostKind = "message" | "note";

export const EMPTY_POST = "Write something or attach a file.";

/** The entries of one record, newest first. The next page starts after the last entry shown, so a
 * post that arrives in between neither repeats nor hides one. */
export function useThread(path: string) {
  return useInfiniteQuery({
    queryKey: ["chatter", path],
    queryFn: (context) =>
      readJSON<Schemas["Page"]>(context.pageParam, refetching(context)),
    initialPageParam: `${path}messages/`,
    getNextPageParam: (page) => page.next,
    retry: false,
  });
}
export function useThreadChanged(path: string) {
  const { queryClient } = useServices();
  return () => queryClient.invalidateQueries({ queryKey: ["chatter", path] });
}

/** Ctrl Enter in `box` does what its first button does. */
export function useSendKey(
  box: RefObject<HTMLTextAreaElement | null>,
  send: () => void,
) {
  useShortcut("send", (event) => {
    // the list of people took the key, an input method is still writing, or it is another box
    if (event.defaultPrevented || event.isComposing || event.repeat) return;
    if (event.target !== box.current) return;
    event.preventDefault();
    send();
  });
}

/** Where a box stood, by draft, while Edit, Save or Discard draws it anew: the cursor in it, and
 * its distance from the top of the window when it was in sight. */
const places = new Map<
  string,
  { cursor?: [number, number]; top: number | null }
>();

/** Scroll what holds `area` until it stands `top` below the window's top edge again. */
function scrollBack(area: HTMLElement, top: number) {
  const off = () => area.getBoundingClientRect().top - top;
  for (let held = area.parentElement; held; held = held.parentElement)
    if (/auto|scroll/.test(getComputedStyle(held).overflowY))
      held.scrollBy({ top: off(), behavior: "instant" });
  window.scrollBy({ top: off(), behavior: "instant" });
}

/** The person's place goes over to the box drawn in this one's stead, before the form looks where
 * the focus is; forgotten right after, so coming back later takes no focus. */
export function useKeptPlace(
  key: string,
  box: RefObject<HTMLTextAreaElement | null>,
) {
  useLayoutEffect(() => {
    const area = box.current!;
    const place = places.get(key);
    if (place?.cursor) {
      area.focus({ preventScroll: true });
      area.setSelectionRange(...place.cursor);
    }
    // In the next frame: what stands above the box may not all be drawn yet.
    const { top = null } = place ?? {};
    // Not when the box was not being written and the person is in another field by then (the form
    // Edit opened): the page stays with that field.
    if (top !== null)
      requestAnimationFrame(() => {
        if (place?.cursor || !writable(document.activeElement))
          scrollBack(area, top);
      });
    return () => {
      const { top, bottom } = area.getBoundingClientRect();
      const focused = document.activeElement === area;
      places.set(key, {
        cursor: focused ? [area.selectionStart, area.selectionEnd] : undefined,
        top: bottom > 0 && top < window.innerHeight ? top : null,
      });
      queueMicrotask(() => places.delete(key));
    };
  }, [key, box]);
}

const drafts = new Map<string, unknown>();
const readers = new Set<() => void>();
const listen = (reader: () => void) => {
  readers.add(reader);
  return () => readers.delete(reader);
};
/** State that outlives its component: Edit of the record draws the form again, and what a person
 * was writing in the chatter must still be there. What the drawing before it still does (a post
 * under way, an open file window) reaches the new one. `null` ends the draft. */
export function useDraft<T>(key: string) {
  const read = () => (drafts.get(key) as T | undefined) ?? null;
  return [
    useSyncExternalStore(listen, read),
    (next: T | null | ((now: T | null) => T)) => {
      const value =
        typeof next === "function"
          ? (next as (now: T | null) => T)(read())
          : next;
      if (value === null) drafts.delete(key);
      else drafts.set(key, value);
      readers.forEach((reader) => reader());
    },
  ] as const;
}

// The last character is not a full stop or bracket: that ends the sentence, not the address. One
// expression, so the time grows with the length of the text and not with its square.
const URLS = /https?:\/\/[^\s<>"']*[^\s<>"'.,;:!?)\]]/gi;
/** The text in pieces: an address of a web page is a piece with `href`, the rest is plain. */
export function linked(text: string): { text: string; href?: string }[] {
  const pieces: { text: string; href?: string }[] = [];
  let end = 0;
  for (const match of text.matchAll(URLS)) {
    const [href] = match;
    if (!URL.canParse(href)) continue;
    pieces.push({ text: text.slice(end, match.index) }, { text: href, href });
    end = match.index + href.length;
  }
  return [...pieces, { text: text.slice(end) }].filter((piece) => piece.text);
}

/** The day of an entry, in the words of the person's own calendar. */
export function dayOf(value: string) {
  const date = new Date(value);
  const ago = (days: number) => {
    const day = new Date();
    day.setDate(day.getDate() - days);
    return day.toDateString();
  };
  if (date.toDateString() === ago(0)) return "Today";
  if (date.toDateString() === ago(1)) return "Yesterday";
  return date.toLocaleDateString("en-GB", { dateStyle: "long" });
}
