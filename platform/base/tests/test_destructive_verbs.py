"""Decision 0176, Q8: a destructive verb is declared as one in the XML. Its button is marked
`destructive="1"`, sits in the gear (`class="btn-menu"`) and carries a `confirm` sentence the
dialog shows under "<Verb> <name>?". The set of verbs is the audit's: delete, revoke, deactivate,
archive and delete_data; Clear history is the chatter's."""

from base.view_engine.declarations import Button, walk
from base.view_engine.registry import declarations

DESTRUCTIVE = {
    "delete",
    "stop",
    "request_stop",
    "revoke",
    "deactivate",
    "archive",
    "delete_data",
    "reset_sign_in",
    "sign_out_everywhere",
    "clear_history",
    "remove_password",
    "remove_next_secret",
    "remove_trigger_link",
}


def form_buttons() -> list[tuple[str, Button]]:
    return [
        (model, node)
        for model, found in declarations().items()
        for node in walk(found.form)
        if isinstance(node, Button)
    ]


def test_the_declarations_contain_destructive_verbs():
    assert {b.action for _, b in form_buttons()} >= {"delete", "revoke", "deactivate"}


def test_every_destructive_verb_is_marked_in_the_gear_with_a_confirm_sentence():
    failures = []
    for model, button in form_buttons():
        if button.action not in DESTRUCTIVE:
            continue
        where = f"{model} {button.action}"
        if getattr(button, "destructive", False) is not True:
            failures.append(f"{where}: not marked destructive")
        if not str(getattr(button, "confirm", "")).strip():
            failures.append(f"{where}: no confirm string")
        if button.kind != "menu":
            failures.append(f"{where}: not in the gear (kind {button.kind!r})")
    assert not failures, "\n" + "\n".join(failures)


def test_a_button_marked_destructive_is_one_of_the_destructive_verbs_and_confirms():
    failures = [
        f"{model} {button.action}"
        for model, button in form_buttons()
        if getattr(button, "destructive", False)
        and (button.action not in DESTRUCTIVE or not getattr(button, "confirm", ""))
    ]
    assert not failures, failures
