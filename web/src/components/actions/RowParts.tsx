import { useState, type ComponentProps } from "react";
import { Button } from "../ui/Button";
import { Status } from "../views/Fields";

/** The badge of the row that is this browser, in the look the lists use. Its cell takes
 * `styles.badged`. */
export function HereBadge({ label }: { label: string }) {
  return <Status value="" look={{ label, tone: "neutral", icon: "check" }} />;
}

/** A button that writes: busy until the answer is there, so that a second press sends nothing.
 * `onPress` reports its own failure. */
export function BusyButton({
  onPress,
  ...props
}: Omit<ComponentProps<typeof Button>, "onPress" | "loading"> & {
  onPress: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <Button
      {...props}
      loading={busy}
      onPress={() => {
        setBusy(true);
        void onPress().finally(() => setBusy(false));
      }}
    />
  );
}
