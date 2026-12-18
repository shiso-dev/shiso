"""Record the wanted state of a module and audit it (MOD5 part 1b). Nothing is applied here."""

from django.contrib.auth.base_user import AbstractBaseUser

from base.audit import services as audit
from base.modules.models import Module
from base.modules.plan import delete_plan, install_plan

S = Module.State


def request_install(actor: AbstractBaseUser, row: Module) -> None:
    names, _ = install_plan(row)
    Module.objects.filter(name__in=names, state__in=(S.AVAILABLE, S.FAILED)).update(
        state=S.TO_INSTALL
    )
    audit.record(actor, "module.install_requested", row, detail={"modules": ", ".join(names)})


def request_leave(actor: AbstractBaseUser, row: Module, *, delete_data: bool) -> None:
    row.state, row.delete_data = S.TO_UNINSTALL, delete_data
    row.save(update_fields=["state", "delete_data"])
    if delete_data:
        tables = ", ".join(t["table"] for t in delete_plan(row.name))
        audit.record(actor, "module.delete_requested", row, detail={"tables": tables})
    else:
        audit.record(actor, "module.disable_requested", row)


def cancel_change(actor: AbstractBaseUser, row: Module) -> None:
    """Clear a wanted state not yet applied. A cancelled install also drops the dependencies it
    added, unless another waiting install still needs them."""
    dropped = [row.name]
    if row.state == S.TO_INSTALL:
        waiting = {m.name: m for m in Module.objects.filter(state=S.TO_INSTALL)}
        drop = {row.name}
        grew = True
        while grew:
            grew = False
            needed = {d for n, m in waiting.items() if n not in drop for d in m.depends}
            wanted = {d for n in drop for d in waiting[n].depends if d in waiting}
            if more := {d for d in wanted if d not in needed} - drop:
                drop |= more
                grew = True
        dropped = sorted(drop)
        Module.objects.filter(name__in=drop).update(state=S.AVAILABLE)
    else:
        Module.objects.filter(pk=row.pk).update(state=S.INSTALLED, delete_data=False)
    audit.record(actor, "module.change_cancelled", row, detail={"modules": ", ".join(dropped)})
