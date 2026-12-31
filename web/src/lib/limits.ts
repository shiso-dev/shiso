/** Named timings and limits the engine shares (U5q): one place to read or change each number. */

export const MS_PER_MINUTE = 60_000;
export const MINUTES_PER_HOUR = 60;
export const MINUTES_PER_DAY = 1440;

/** How long cached views stay fresh. */
export const STALE_FRESH_MS = 30_000;
export const STALE_SLOW_MS = MS_PER_MINUTE;
/** A client page's permission check outlives the gap between the route loader and the page mounting. */
export const CLIENT_ACTION_GC_MS = 10_000;

/** How long the pointer or focus must rest on a link before its data is prefetched. The router
 * uses the same delay for its own route preload, so a fast sweep over a list starts nothing. */
export const PREFETCH_INTENT_MS = 50;

/** Polling: the overview, an operation that can still change, and the health on show (readings
 * come once a minute). */
/** The longest an arriving page waits for its charts; their cards have their size without them. */
export const ARRIVAL_WAIT_MS = 1000;
export const POLL_OVERVIEW_MS = MS_PER_MINUTE;
export const POLL_OPERATION_MS = 10_000;
/** While a person looks at a window that waits for a server: often for the first minute. */
export const POLL_WAITING_MS = 2000;
export const waitPoll = (since: number) =>
  Date.now() - since < MS_PER_MINUTE ? POLL_WAITING_MS : POLL_OPERATION_MS;
export const POLL_HEALTH_MS = MS_PER_MINUTE;
/** A grouped list reads every opened group again with its heads: with more open than this, less often. */
export const GROUPS_AT_FULL_PACE = 5;
export const POLL_MANY_GROUPS_MS = 30_000;

/** A toast stays this long. The countdown in Toasts.module.css must run for the same time. */
export const TOAST_MS = 4000;
/** An undo toast waits this long before the change is sent. */
export const UNDO_MS = 6000;
/** A "done" button shows its past-tense label this long, then reverts. */
export const DONE_MS = 2500;
/** A load shorter than this shows no indicator at all (decision 0175). */
export const LOADING_DELAY_MS = 250;
/** After this long a pending request offers a retry. */
export const SLOW_REQUEST_MS = 10_000;
/** A read that failed this short a time ago is not asked again by the part that arrives. */
export const JUST_FAILED_MS = 5_000;
export const GLOBAL_SEARCH_DEBOUNCE_MS = 200;
export const PICKER_DEBOUNCE_MS = 250;
/** Choices a record picker shows before "Search more…", as many as Odoo. */
export const PICKER_CHOICES = 7;

export const MAX_PAGE_SIZE = 100;
export const MAX_PINS = 20;
export const MAX_FILTER_NAME = 100;
export const MAX_DOMAIN_TOKENS = 100;
export const MAX_DOMAIN_DEPTH = 30;
/** Width weight of a number, status or type column against an ordinary one (1). */
export const NARROW_COLUMN_WEIGHT = 0.65;
/** A count in a badge of the header is two digits at most; its name says it exactly. */
export const shortCount = (count: number) =>
  count > 99 ? "99+" : String(count);
