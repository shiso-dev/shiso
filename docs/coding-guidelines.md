# SHISO coding guidelines

SHISO's module authors are mainly Odoo partners, so SHISO follows Odoo's conventions wherever they fit (decisions 0162 and 0165). Every module, core or add-on, looks the same. A developer who opens any module knows where everything is. Checks in the test suite enforce what can be checked.

Odoo's own guidelines are the model: <https://www.odoo.com/documentation/latest/contributing/development/coding_guidelines.html>. SHISO reads Odoo to understand, and never copies its code.

## 1. One way per concern
Before adding anything, ask: does SHISO already have a way to do this? If it does, use it. A second way needs the owner's decision first (0162).
- **Extending another module:** inheritance only. `_inherit` for models, `inherit_id` and `xpath` for views, subclassing for controllers.
- **Access:** the access CSV and record rules. Python only for rules that depend on a record's state.
- **Conditions:** Odoo domains, everywhere.
- **Labels, choices, messages and settings:** defined once, never repeated as literals.

## 2. Module layout
```
<module>/
  __init__.py
  __manifest__.py
  README.md
  models/         one file per model, plus common.py for shared helpers
  views/          <model>_views.xml, <module>_menus.xml
  security/       ir.model.access.csv, <model>_security.xml (record rules), <app>_permissions.xml
  data/           <model>_data.xml
  controllers/    <module>.py; an extension of another module's controller goes in <that module>.py
  extensions.py   `Extends` classes that `_inherit` another module's models (decision 0163)
  schedules.py    the jobs the module runs on a timer (`base/scheduling.py`); plain data
  jobs.py         the Temporal activities it brings, and the lists the main worker reads
  job_workflows.py  its workflow classes; no Django
  shell.py        what the module adds to Attention, the search and the pinned pages
  api_names.py    the names of its choices in the OpenAPI file; imports nothing at the top
  static/description/   index.html, icon.svg
  migrations/     Django-generated
  tests/          test_<feature>.py
```
A module with several Django apps (`base`, `fleet`) keeps the same layout inside each app. Create only the folders a module needs; never create empty ones.

## 3. File names
- Only `[a-z0-9_]`.
- **Model file:** the model name in snake case (`agent_task.py` for `AgentTask`).
- **Views:** `<model>_views.xml` holds that model's views and its actions. Menus go in `<module>_menus.xml`.
- **Security:** `ir.model.access.csv`; record rules go in `<model>_security.xml`.
- **Data:** `<model>_data.xml`.
- **Permissions:** `security/<app>_permissions.xml` holds the `shiso.permission`, `shiso.permission_group` and `shiso.permission_level` records (decision 0167). Their IDs follow the data rule: `shiso_permission_<key>`, `shiso_permission_group_<name>`, `shiso_permission_level_<key>`.

## 4. Record IDs (XML)
`<model_name>` is the model's technical name, the app label and Django's lower-case model name, with `.` replaced by `_`: `tenancy.client` becomes `tenancy_client`, and `accounts.apitoken` becomes `accounts_apitoken`. It is the same name the generic API and the model IDs (`base.model_accounts_apitoken`) use. A file named after a model uses the same form: `accounts_apitoken_views.xml`.

Records that belong to no model (a client action and its menu) use the module name in place of `<model_name>`: `accounts_action_security`, `accounts_menu_security`. One data file may hold several models' records, named after the main model, as in Odoo: `accounts_role_data.xml` holds the roles and their permission levels. File names repeat across modules where the model does: each module's audit event types are in its own `audit_auditeventtype_data.xml`.

| Record | ID |
|---|---|
| View | `<model_name>_view_<type>`, for example `tenancy_client_view_form`, `tenancy_client_view_list`, `tenancy_client_view_search` |
| View that inherits another module's view | `<model_name>_view_<type>_inherit_<this module>` |
| Main action | `<model_name>_action`, where `<model_name>` is the model the action opens (`res_model`); the action lives in that model's views file |
| Other action | `<model_name>_action_<detail>`, by the same rule |
| Menu | `<model_name>_menu`; a top-level group menu is `menu_<area>` |
| Record rule | `<model_name>_rule_<who>`, in `<model>_security.xml`; `<who>` is `user`, `administrator`, or the permission name |
| Data record | `<model_name>_<natural key>`, for example `accounts_role_developer`, `accounts_rolecapability_developer_view_inventory`, `tenancy_partnerinstallation_singleton`, `audit_auditeventtype_discovery_scan_recorded` (dots in a key become `_`) |
| Any view type, SHISO's own included | `<model_name>_view_<type>`: `_view_card`, `_view_workspace` |

## 5. Python
- **Field names follow Django, not Odoo.** This is the one stated difference (owner, 20 November). A link to one record is named after the record (`client`), and Django stores it in the column `client_id`. A link to many is plural (`targets`). Odoo would write `client_id` and `target_ids`, but renaming would change the API and every query.
- **Clear names.** A function says what it returns or does. Avoid abbreviations.
- **Short functions.** Ruff's complexity check (C901) has a limit of 10 (0165). Split a function by its steps; do not hide complexity behind flags.
- **No repeated literals.** A label, choice, message, permission name or setting is defined once (in the model, `action_reasons.py`, a data file or settings) and referenced from there.
- **Comments explain why,** in one line. The code shows what.
- **Errors stop loudly,** naming the module, file and line, as the loaders do.

## 6. XML
- Odoo's tags and attributes wherever the meaning is the same (decision 0161). SHISO-only tags are used only for SHISO-only things.
- A node is identified by its `name`, unique within its view.
- Conditions (`invisible`) are domains.

## 7. Tests
- Test files are named by feature (`test_menu_visibility.py`), not by packet.
- Each rule a decision sets has a test that fails when the rule breaks.
- Write the failing test first.

### Locked tests
- The orchestrator locks the test author's files with `scripts/lock_tests.py docs/evidence/locks/<packet>.lock <path>...` and commits the lock file.
- `scripts/check_locked_tests.py` fails if a locked file is changed, deleted or renamed. With `--diff-base <commit>` it also fails on a newly added `skip`, `xfail`, `skipif`, `.skip` or `.only`.
- A builder never edits a locked test; if one looks wrong, it stops and reports.
- When a later packet legitimately changes the behaviour, the orchestrator relocks the file in a commit titled `tests: relock <packet>: <reason>`.

## 8. Checks that enforce these guidelines
- the module import check (`tests/test_module_imports.py`);
- the layout test (`tests/test_module_layout.py`);
- the naming check, for file names and record IDs (0165);
- ruff, including C901 at 10;
- mypy;
- `makemigrations --check`;
- the locked-tests check (`scripts/check_locked_tests.py`).
