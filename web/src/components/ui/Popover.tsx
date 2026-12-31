import { useContext, useEffect, useRef, type ComponentProps } from "react";
import {
  OverlayTriggerStateContext,
  Popover as AriaPopover,
  PopoverContext,
} from "react-aria-components";
import { useRouter } from "@tanstack/react-router";
import { later } from "../../lib/error-routing";

/** `back` runs when Back arrives with this layer on top: it is the layer's own guarded close
 * (an unsaved-changes layer may stay open, and then gets its entry again). The engine
 * (lib/back-layers.ts) loads with the first layer, so the first screen stays small. */
export function useBackLayer(back: () => void, active = true) {
  const latest = useRef(back);
  latest.current = back;
  const history = useRouter({ warn: false })?.history;
  useEffect(() => {
    if (!active) return;
    let closed = false; // before the engine was there: it never gets an entry
    const added = later(() => import("../../lib/back-layers"))().then(
      (engine) => (closed ? undefined : engine.addLayer(latest, history)),
    );
    return () => {
      closed = true;
      void added.then((remove) => remove?.());
    };
  }, [active, history]);
}

/** react-aria's Popover as a layer Back closes (feature 12): menus, submenus, listboxes, the
 * command menu and the search panel all use it. */
export function Popover(props: ComponentProps<typeof AriaPopover>) {
  // A Select or ComboBox hands its open state down through PopoverContext, a MenuTrigger or
  // DialogTrigger through OverlayTriggerStateContext; a Popover of neither is not a layer.
  const given = useContext(PopoverContext) as ComponentProps<
    typeof AriaPopover
  > | null;
  const state = useContext(OverlayTriggerStateContext);
  const change = props.onOpenChange ?? given?.onOpenChange;
  useBackLayer(
    () => (change ? change(false) : state?.close()),
    props.isOpen ?? given?.isOpen ?? state?.isOpen ?? false,
  );
  // react-aria closes a non-modal popover when the page scrolls, which throws away what is being
  // typed in its field. Every other close it asks for passes.
  const onOpenChange =
    props.isNonModal && change
      ? (open: boolean) => {
          if (window.event?.type !== "scroll") change(open);
        }
      : props.onOpenChange;
  return <AriaPopover {...props} onOpenChange={onOpenChange} />;
}
