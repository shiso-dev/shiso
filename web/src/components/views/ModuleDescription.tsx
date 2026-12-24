import { useEffect, useRef } from "react";
import { fields, text } from "./Fields";
import styles from "./Views.module.css";

/** The page is drawn in the colours of the app's theme, which the frame itself already wears. */
function paint(frame: HTMLIFrameElement) {
  const colours = frame.contentDocument?.querySelector("style[data-theme]");
  if (!colours) return;
  const theme = getComputedStyle(frame);
  colours.textContent = `:root { color-scheme: ${theme.colorScheme}; }
body { color: ${theme.color}; background: ${theme.backgroundColor}; }
a { color: ${theme.getPropertyValue("--accent")}; }`;
}

/** The frame takes the height of its page (so it has no scrollbar of its own) and the page is set in
 * SHISO's font: the app's own `@font-face` rules are copied in, and the frame's policy allows fonts
 * from this origin only. */
function fit(frame: HTMLIFrameElement) {
  const page = frame.contentDocument;
  if (!page) return;
  const faces = [...document.styleSheets]
    .flatMap((sheet) => [...sheet.cssRules])
    .filter((rule) => rule instanceof CSSFontFaceRule)
    .map((rule) => rule.cssText);
  const style = page.createElement("style");
  style.textContent = `${faces.join("\n")}\nbody { font-family: "IBM Plex Sans", system-ui, sans-serif; }`;
  const colours = page.createElement("style");
  colours.dataset.theme = "";
  page.head.append(style, colours);
  paint(frame);
  frame.style.height = `${page.documentElement.scrollHeight}px`;
}

/** A module's description page. It is the module author's HTML, so it only ever appears in a
 * sandboxed frame (`allow-same-origin` only, so its own images load; no script) from its own route, never in this page. */
export function ModuleDescription({
  url,
  label,
}: {
  url: string;
  label: string;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  useEffect(() => {
    // The theme can change while the page is open.
    const watch = new MutationObserver(() => paint(frame.current!));
    watch.observe(document.documentElement, {
      attributeFilter: ["data-theme"],
    });
    return () => watch.disconnect();
  }, []);
  return (
    <iframe
      ref={frame}
      className={styles.description}
      title={label}
      src={url}
      sandbox="allow-same-origin"
      referrerPolicy="no-referrer"
      onLoad={(event) => fit(event.currentTarget)}
    />
  );
}

fields.add("module_description", ({ value, node }) => (
  <ModuleDescription url={text(value)} label={node.label} />
));
