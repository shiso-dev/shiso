/** Forms with changes that are not saved yet. The sign-out warning mentions them (decision 0123). */
let held = 0;
export function holdUnsaved() {
  held += 1;
  return () => {
    held -= 1;
  };
}
export const hasUnsaved = () => held > 0;
