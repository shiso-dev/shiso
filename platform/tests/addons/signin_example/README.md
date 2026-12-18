# signin_example

A test add-on, loaded only by `tests/signin_settings.py` (through `SHISO_ADDONS_PATH`). It shows how an add-on extends sign-in.

## What it does

- Subclasses the `base` sign-in controller and adds one line of text to the sign-in page.
- Adds one route, `signin-example/status`, which goes through the same middleware as every other page (the two-step gate included).

## Depends on

`base`.

## Settings

None.
