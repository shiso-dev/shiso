import { useId, type ReactNode } from "react";
import {
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
  type ModalOverlayProps,
} from "react-aria-components";
import { Button } from "../ui/Button";
import { useBackLayer } from "../ui/Popover";
import { useSwipeDismiss } from "../../lib/swipe";
import styles from "./Views.module.css";

/** The shared dialog chrome, as in Odoo (decision 0122): a header with the title and a close
 * button, a body, and a footer with the primary button first. `close` is already guarded by
 * the caller's unsaved-changes rule. */
export function DialogShell({
  close,
  dismissable = true,
  swipeable = true,
  overPanel = false,
  wide = false,
  description,
  restoreFocus,
  layered = true,
  children,
}: {
  close: () => void;
  /** False for a question asked while a navigation waits: the history entry of a layer would be
   * pushed into the middle of it. */
  layered?: boolean;
  dismissable?: boolean;
  /** Swipe down on the header closes it through `close`. Irreversible confirmations (revoke,
   * delete) turn it off: they must be answered, never swiped away (feature 10). */
  swipeable?: boolean;
  /** It opens over a panel without closing it: the error dialog, and a window opened from a
   * field in the panel. */
  overPanel?: boolean;
  /** As wide as a page, for a list to choose from or something to read in lines, such as a log.
   * Its top stays where it is while what stands below comes and goes. */
  wide?: boolean;
  /** Read out with the dialog, for example how required fields are marked. */
  description?: string;
  /** Where the focus goes when the dialog has closed, if not back to what opened it. Said here and
   * not set by the caller: an open dialog takes the focus back. */
  restoreFocus?: ModalOverlayProps["restoreFocus"];
  children: ReactNode;
}) {
  useBackLayer(dismissable ? close : () => {}, layered);
  const note = useId();
  const swipe = useSwipeDismiss<HTMLDivElement>({
    axis: "y",
    enabled: dismissable && swipeable,
    from: `.${styles.dialogHeader}`,
    onDismiss: close,
  });
  return (
    <ModalOverlay
      isOpen
      isDismissable={dismissable}
      isKeyboardDismissDisabled={!dismissable}
      className={`${styles.overlay} ${wide ? styles.overlayTop : ""}`}
      restoreFocus={restoreFocus}
      data-window
      data-over-panel={overPanel || undefined}
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <Modal
        className={styles.modal}
        data-wide={wide || undefined}
        ref={swipe.ref}
        onPointerDown={swipe.onPointerDown}
      >
        <Dialog aria-describedby={description ? note : undefined}>
          {description && (
            <p id={note} className={styles.sr}>
              {description}
            </p>
          )}
          {children}
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
export function DialogHeader({
  title,
  close,
  disabled = false,
}: {
  title: string;
  close: () => void;
  disabled?: boolean;
}) {
  return (
    <div className={styles.dialogHeader}>
      <Heading slot="title" className={styles.dialogTitle}>
        {title}
      </Heading>
      <Button
        iconOnly
        kind="ghost"
        icon="cross"
        isDisabled={disabled}
        onPress={close}
      >
        Close
      </Button>
    </div>
  );
}
export function DialogBody({ children }: { children: ReactNode }) {
  return <div className={styles.dialogBody}>{children}</div>;
}
export function DialogFooter({ children }: { children: ReactNode }) {
  return <div className={styles.dialogFooter}>{children}</div>;
}
