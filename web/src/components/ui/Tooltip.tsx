import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Button,
  Tooltip as AriaTooltip,
  TooltipTrigger,
} from "react-aria-components";
import { Icon } from "../views/Icon";
import styles from "../views/Views.module.css";

/** How long the pointer rests before a tooltip opens. */
export const TOOLTIP_DELAY_MS = 300;

/** The one tooltip (decision 0130): react-aria's, with the menu shadow and the theme tokens.
 * It opens on hover and on keyboard focus after a short delay, closes on Escape, and is linked
 * to its trigger by aria-describedby. The child must be a react-aria Button or Link. Help
 * icons and, later, shortcut hints are both this component. */
export function Tooltip({
  content,
  children,
  isOpen,
  onOpenChange,
}: {
  content: ReactNode;
  children: ReactNode;
  isOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  return (
    <TooltipTrigger
      delay={TOOLTIP_DELAY_MS}
      closeDelay={0}
      isOpen={isOpen}
      onOpenChange={onOpenChange}
    >
      {children}
      <AriaTooltip className={styles.tooltip} offset={4}>
        {content}
      </AriaTooltip>
    </TooltipTrigger>
  );
}

/** The "?" after a label that has help (Odoo's form label help), a Lucide icon with the help
 * in a tooltip. A click or a tap opens it; a second tap, or a tap anywhere else, closes it. */
export function HelpTip({ text, label }: { text: string; label: string }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (event: PointerEvent) => {
      if (!trigger.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [open]);
  return (
    <Tooltip content={text} isOpen={open} onOpenChange={setOpen}>
      <Button
        ref={trigger}
        className={styles.helpTip}
        aria-label={`Help: ${label}`}
        onPress={(event) => {
          // the trigger closes its tooltip when a press starts, so a click opens it here
          if (event.pointerType === "mouse") setOpen(true);
          if (event.pointerType === "touch") setOpen((current) => !current);
        }}
      >
        <Icon name="circle-help" />
      </Button>
    </Tooltip>
  );
}
