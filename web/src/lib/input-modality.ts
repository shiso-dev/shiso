/** Was the last input a pointer press? Keyboard activation of a link or tab also fires a click, so
 * "pointer-initiated" (decision 0131) is read from the last real input, not from the click. */
let pointer = false;
if (typeof window !== "undefined") {
  window.addEventListener("pointerdown", () => (pointer = true), true);
  window.addEventListener("keydown", () => (pointer = false), true);
}
export const lastInputWasPointer = () => pointer;
