/** A path the server answers itself, never a screen of this app: opening it must load a new
 * document. The list is the exclusion in the `shell` route of `platform/shiso/urls.py`. */
const SERVER_PATH =
  /^\/(?:(?:api|agent|accounts|static|setup|invite)\/|account-ready$|healthz$|readyz$)/;

/** Open `href`: a server path loads a new document, anything else goes to the app's router. */
export function openHref(href: string, openAction: (route: string) => void) {
  if (SERVER_PATH.test(href)) window.location.assign(href);
  else openAction(href);
}
