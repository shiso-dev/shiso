# Accessibility

SHISO's web interface aims to meet WCAG 2.2 level AA.

## How it is checked

- Every page the browser tests open is scanned with axe-core for the WCAG 2.0, 2.1 and 2.2 A and AA rules, and a test fails on any violation.
- Colour pairs are checked for contrast: 4.5:1 for text and 3:1 for other interface parts. A brand colour chosen for an installation is checked the same way, and one that fails is refused.
- Layouts are checked at fixed widths. Sign-in, invitation and simple status pages work from 320 px wide, which is the same as 400% zoom, with no sideways scrolling. The workspace is designed for 1280 px and wider, stays usable at 1024 px, and is checked at 640 px, which is 200% zoom.
- Supported browsers: current Chrome, Edge and Firefox. WebKit runs in CI but is not tested by hand.

## Known limits

- The workspace (lists, record pages, operation review) is built for desktop screens. On a phone, only sign-in and simple status pages are supported.
- Automated checks find only part of all accessibility problems. The interface has not yet had a full manual review with screen readers and other assistive technology.

## Reporting a barrier

If something in SHISO is hard or impossible to use with your setup, tell us through the contact address in `SECURITY.md`. Say which page, what you tried, and which browser and assistive technology you use.
