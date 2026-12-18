import type { ComponentProps } from "react";
import { SHORTCUTS, type ShortcutId } from "../../lib/shortcuts";
import { Button } from "./Button";
import { Kbd } from "./Kbd";
import { Tooltip } from "./Tooltip";

/** A button that has a keyboard shortcut: `aria-keyshortcuts` plus the shared tooltip with the
 * keys, both read from the registry. */
export function ShortcutButton({
  shortcut,
  ...rest
}: ComponentProps<typeof Button> & { shortcut: ShortcutId }) {
  return (
    <Tooltip
      content={
        <>
          {SHORTCUTS[shortcut].label}
          <Kbd id={shortcut} />
        </>
      }
    >
      <Button {...rest} shortcut={shortcut} />
    </Tooltip>
  );
}
