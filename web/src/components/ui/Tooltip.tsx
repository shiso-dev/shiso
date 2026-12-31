import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type Ref,
  type RefObject,
} from "react";
import {
  Button,
  Tooltip as AriaTooltip,
  TooltipTrigger,
} from "react-aria-components";
import { Icon } from "../views/Icon";
import styles from "../views/Views.module.css";

/** How long the pointer rests before a tooltip opens. */
export const TOOLTIP_DELAY_MS = 300;

/** The last press, until the pointer has left its spot or Tab moves on. */
let pressed: { x: number; y: number; at: number } | null = null;
const SPOT_PX = 8; // a hand is never quite still
window.addEventListener(
  "pointerdown",
  (e) => (pressed = { x: e.clientX, y: e.clientY, at: performance.now() }),
  true,
);
window.addEventListener(
  "pointermove",
  (e) => {
    if (
      pressed &&
      Math.hypot(e.clientX - pressed.x, e.clientY - pressed.y) > SPOT_PX
    )
      pressed = null;
  },
  true,
);
window.addEventListener(
  "keydown",
  (e) => {
    if (e.key === "Tab") pressed = null;
  },
  true,
);

/** The space between a window and what it stands beside. */
const GAP = 4;

/** The one tooltip (decision 0130): react-aria's, with the menu shadow and the theme tokens.
 * It opens on hover and on keyboard focus after a short delay, closes on Escape, and is linked
 * to its trigger by aria-describedby. The child must be a react-aria Button or Link. Help
 * icons and, later, shortcut hints are both this component. A button drawn where the person has
 * just pressed (Save, in Edit's place) opens none: it would also take the next Escape. */
export function Tooltip({
  content,
  children,
  isOpen,
  onOpenChange,
  closeDelay = 0,
  tipRef,
  placement,
  anchorRef,
  crossOffset,
  room,
}: {
  content: ReactNode;
  children: ReactNode;
  isOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  closeDelay?: number;
  tipRef?: Ref<HTMLDivElement>;
  placement?: "top" | "top end" | "right" | "right top";
  /** What the window stands beside, when that is more than its trigger. */
  anchorRef?: RefObject<Element | null>;
  crossOffset?: number;
  /** The most height the window may take; what does not fit scrolls inside. */
  room?: number;
}) {
  const [open, setOpen] = useState(false);
  const [drawn] = useState(() => performance.now());
  return (
    <TooltipTrigger
      delay={TOOLTIP_DELAY_MS}
      closeDelay={closeDelay}
      isOpen={isOpen ?? open}
      onOpenChange={(next) => {
        if (next && pressed && pressed.at < drawn) return;
        setOpen(next);
        onOpenChange?.(next);
      }}
    >
      {children}
      <AriaTooltip
        ref={tipRef}
        className={
          room === undefined
            ? styles.tooltip
            : `${styles.tooltip} ${styles.capped}`
        }
        style={
          room === undefined
            ? undefined
            : ({ "--help-room": `${room}px` } as CSSProperties)
        }
        offset={GAP}
        crossOffset={crossOffset}
        placement={placement}
        {...(anchorRef && { triggerRef: anchorRef })}
      >
        {content}
      </AriaTooltip>
    </TooltipTrigger>
  );
}

/** The whole text of a cut table cell, beside it while the keyboard is there. No trigger of
 * react-aria's: the list says which cell is cut. */
export function CutTip({
  cell,
  text,
  close,
}: {
  cell: HTMLElement;
  text: string;
  close: () => void;
}) {
  return (
    <TooltipTrigger
      isOpen
      // the arrows scroll a row into view as they reach it: that is not leaving it
      onOpenChange={(open) => {
        if (!open && window.event?.type !== "scroll") close();
      }}
    >
      <AriaTooltip
        triggerRef={{ current: cell }}
        className={styles.tooltip}
        offset={GAP}
        placement="top start"
      >
        {text}
      </AriaTooltip>
    </TooltipTrigger>
  );
}

/** How long a help stays after the pointer left it, to reach the text over the gap. */
const HELP_CLOSE_DELAY_MS = 200;
/** From here one side of a column or icon has room for a long help; narrower, it opens above
 * or below. */
const BESIDE_MEDIA = "(min-width: 64rem)";
/** react-aria's own space between a window and the screen's edge. */
const EDGE = 12;
const ARROW_STEPS: Record<string, number> = { ArrowDown: 40, ArrowUp: -40 };

/** A help of several lines is a list, "Word: meaning" with the word strong. */
function helpText(text: string): ReactNode {
  const lines = text.split("\n");
  if (lines.length === 1) return text;
  return (
    <ul className={styles.helpList}>
      {lines.map((line) => {
        // the last colon: a word may hold one ("Last check: offline")
        const cut = line.lastIndexOf(": ") + 1;
        return (
          <li key={line}>
            {cut > 0 && <strong>{line.slice(0, cut)}</strong>}
            {line.slice(cut)}
          </li>
        );
      })}
    </ul>
  );
}

type Spot = Pick<
  Parameters<typeof Tooltip>[0],
  "placement" | "crossOffset" | "room"
>;

/** Where a long help stands on a wide screen. Beside a column, from under the row of heads so it
 * covers no head; with no room at the right, above the head. Beside any other icon. */
function longSpot(column: Element | null | undefined): Spot {
  if (!column) return { placement: "right" };
  const head = column.getBoundingClientRect();
  const root = getComputedStyle(document.documentElement);
  const width =
    parseFloat(root.getPropertyValue("--tooltip-list-width")) *
    parseFloat(root.fontSize);
  if (
    !(document.documentElement.clientWidth - head.right >= width + GAP + EDGE)
  )
    return { placement: "top end" };
  return {
    placement: "right top",
    crossOffset: head.height,
    room: window.innerHeight - head.bottom - EDGE,
  };
}

/** The pointer is in the window, or in the column it explains from the head to the window. */
function overColumn(
  { clientX: x, clientY: y }: PointerEvent,
  column: Element,
  tip: Element,
): boolean {
  const head = column.getBoundingClientRect();
  const box = tip.getBoundingClientRect();
  const inWindow =
    x >= box.left && x <= box.right && y >= box.top && y <= box.bottom;
  return (
    inWindow ||
    // as far right as the window starts: the gap beside the column counts
    (x >= head.left &&
      x <= Math.max(head.right, Math.min(box.left, head.right + GAP)) &&
      y >= Math.min(head.top, box.bottom) &&
      y <= Math.max(head.bottom, box.bottom))
  );
}

/** While the pointer is in the column of an open help the window stays, however slow the hand;
 * once it has left both, the window closes. `held` says react-aria's own close has to wait. */
function useColumnHold(
  open: boolean,
  close: () => void,
  trigger: RefObject<Element | null>,
  tip: RefObject<Element | null>,
): RefObject<boolean> {
  const held = useRef(false);
  useEffect(() => {
    const column = trigger.current?.closest("[role=columnheader]");
    if (!open || !column) return;
    let leaving: number | undefined;
    const leave = () => {
      if (!held.current) return;
      held.current = false;
      leaving = window.setTimeout(close, HELP_CLOSE_DELAY_MS);
    };
    const follow = (event: PointerEvent) => {
      if (event.pointerType === "touch" || !tip.current) return;
      // a pointer that left the browser's window is nowhere
      if (event.type === "pointerout") {
        if (!event.relatedTarget) leave();
      } else if (overColumn(event, column, tip.current)) {
        window.clearTimeout(leaving);
        held.current = true;
      } else leave();
    };
    // a scroll moves the column from under the window: it closes, held or not
    const scrolled = (event: Event) => {
      if ((event.target as Node).contains(trigger.current)) close();
    };
    // another icon that takes the focus opens its own: react-aria closes this one then
    const release = (event: Event) => {
      const at = event.target as Node;
      if (!tip.current?.contains(at) && !trigger.current?.contains(at))
        held.current = false;
    };
    const heard = ["pointerover", "pointermove", "pointerout"] as const;
    heard.forEach((name) => document.addEventListener(name, follow, true));
    document.addEventListener("scroll", scrolled, true);
    document.addEventListener("focusin", release, true);
    return () => {
      window.clearTimeout(leaving);
      held.current = false;
      heard.forEach((name) => document.removeEventListener(name, follow, true));
      document.removeEventListener("scroll", scrolled, true);
      document.removeEventListener("focusin", release, true);
    };
  }, [open, close, trigger, tip]);
  return held;
}

/** The "?" after a label that has help (Odoo's form label help), a Lucide icon with the help
 * in a tooltip. A click or a tap opens it; a second tap, or a tap anywhere else, closes it. */
export function HelpTip({
  text,
  label,
  placement,
  skipTab = false,
}: {
  text: string;
  label: string;
  /** For a help that would cover what it explains where it opens by itself. */
  placement?: Spot["placement"];
  /** Beside a field being filled in, the Tab key goes from field to field, as in Odoo; the field
   * itself is described by the help then. */
  skipTab?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [spot, setSpot] = useState<Spot>();
  const trigger = useRef<HTMLButtonElement>(null);
  const tip = useRef<HTMLDivElement>(null);
  // beside a column head, not only its icon: the values under the head stay in sight
  const [head] = useState(() => ({
    get current() {
      const icon = trigger.current;
      return icon?.closest("[role=columnheader]") ?? icon;
    },
  }));
  const close = useCallback(() => setOpen(false), []);
  const held = useColumnHold(open, close, trigger, tip);
  const show = (next: boolean) => {
    if (next) {
      const column = trigger.current?.closest("[role=columnheader]");
      const long =
        text.includes("\n") && window.matchMedia?.(BESIDE_MEDIA).matches;
      const own = placement && { placement };
      setSpot(own ?? (long ? longSpot(column) : undefined));
    }
    setOpen(next);
  };
  // the trigger closes as a press starts, so a second tap has to remember it was open
  const pressedOpen = useRef(false);
  useEffect(() => {
    if (!open) return;
    const away = (event: PointerEvent) => {
      const at = event.target as Node;
      pressedOpen.current = !!trigger.current?.contains(at);
      if (!pressedOpen.current && !tip.current?.contains(at)) setOpen(false);
    };
    // a press on the text must not take the focus from the icon, which closes
    const keep = (event: MouseEvent) => {
      const box = tip.current;
      if (!box?.contains(event.target as Node)) return;
      const onScrollbar =
        event.target === box && event.offsetX > box.clientWidth;
      if (!onScrollbar) event.preventDefault();
    };
    // the arrows scroll the window, not the table or the page around the icon
    const keys = (event: KeyboardEvent) => {
      // react-aria's own Escape waits for its trigger ref, which is still empty on a list that
      // was just loaded, so the first Escape there did nothing
      if (event.key === "Escape") {
        event.stopPropagation();
        setOpen(false);
        return;
      }
      const step = ARROW_STEPS[event.key];
      const box = tip.current;
      if (!step || !box || box.scrollHeight <= box.clientHeight) return;
      if (document.activeElement !== trigger.current) return;
      event.preventDefault();
      event.stopPropagation();
      box.scrollTop += step;
    };
    document.addEventListener("pointerdown", away, true);
    document.addEventListener("mousedown", keep);
    document.addEventListener("keydown", keys, true);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      document.removeEventListener("mousedown", keep);
      document.removeEventListener("keydown", keys, true);
    };
  }, [open]);
  return (
    <Tooltip
      content={helpText(text)}
      isOpen={open}
      onOpenChange={(next) => {
        if (next || !held.current) show(next);
      }}
      closeDelay={HELP_CLOSE_DELAY_MS}
      tipRef={tip}
      placement={spot?.placement ?? "top"}
      anchorRef={spot ? head : undefined}
      crossOffset={spot?.crossOffset}
      room={spot?.room}
    >
      <Button
        ref={trigger}
        excludeFromTabOrder={skipTab}
        className={styles.helpTip}
        aria-label={`Help: ${label}`}
        onPress={(event) => {
          // the trigger closes its tooltip when a press starts, so a click opens it here
          if (["mouse", "keyboard"].includes(event.pointerType)) show(true);
          if (event.pointerType === "touch") show(!pressedOpen.current);
          pressedOpen.current = false;
        }}
      >
        <Icon name="circle-help" />
      </Button>
    </Tooltip>
  );
}
