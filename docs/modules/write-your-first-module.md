# Write your first module

This guide is written for Odoo partners. You know `__manifest__.py`, `_inherit`, XML views, `ir.model.access.csv`, record rules and data files, so each part below starts from the Odoo piece and then says what SHISO does differently. What is not built the way you might expect is listed under "Known differences" at the end.

A copyable add-on is in [`template/`](template/). It is not on any addons path. It declares one permission with its default level, adds one computed field to `tenancy.Client` and shows it on the client form, so it touches each mechanism below once. The template was loaded as an add-on and read through the API on 17 December 2026 (see the last section).

## 1. What a module is

A module is a folder with a `__manifest__.py`, as in Odoo. The loader (`platform/shiso/modules.py`) reads every manifest at start, before Django loads any app. A manifest is read with `ast.literal_eval` and never run, so it must be a plain dict of literals. A problem stops start with a message that names the module.

- **Core modules** live in `platform/`: `base`, `mail`, `fleet`, `discovery`, `monitoring`, `server_config`, `workflows`, `backup`, `source`. They are always installed.
- **Add-ons** are folders in `SHISO_ADDONS_PATH`, a list of folders separated by your OS path separator (`;` on Windows, `:` elsewhere). Empty by default. Every SHISO process needs the same value, and so do the scripts below. The loader reads `*/__manifest__.py` in each folder and puts the folder on `sys.path`. Give these folders an owner of their own and let SHISO's processes only read them: whoever can write there can change an add-on that is already installed.
- **Installing.** As in Odoo, being on the path is not enough: an add-on loads only when its row says it is installed. Put it on the path, then:
  1. Run `scripts/migrate.sh`. It gives every module it finds a row; a new add-on is "Available", and nothing of it is loaded yet. (Odoo: Update Apps List.)
  2. Open Settings, Modules (administrators), open your add-on and press Install. That records "To install", also for the add-ons yours depends on.
  3. Stop SHISO's processes and run `scripts/apply_modules.sh`. It needs `SHISO_MIGRATE_DB_PASSWORD` and `SHISO_BACKUP_DIR` (a folder for the database backup). It backs up the database, runs your migrations, loads your data files, rebuilds the browser bundle and marks the module "Installed". If a step fails, it restores the database and the old bundle, and the module reads "Failed" with the reason.
  4. Start SHISO's processes again: the web process, the async process and the workers (they run your scheduled jobs). Nothing restarts them for you.
- Disable and Delete work the same way: the button records it, `scripts/apply_modules.sh` does it. Disable keeps the module's tables; Delete removes them with its data. Section 11 says what the screen shows about your module.
- An add-on on the path that is not installed is still read: a mistake in its manifest stops every start.
- `depends` lists module names. Modules start in dependency order. A missing dependency, a cycle, or the same module name found twice stops start.
- **Import rule.** A module may import only itself and the modules it depends on, directly or not. `shiso` (the project package) may be imported by anyone. Imports inside functions, under `TYPE_CHECKING` and in migrations count. There is no exception list. `platform/tests/test_module_imports.py` enforces it. Odoo has no such check.
- If a module needs another module's behaviour, depend on it and extend it (section 4), or subclass its controller (section 9). Do not reach into a module you do not depend on.
- A module is a Django app. A module with one app has `__init__.py` and `apps.py` at its root. A module with several apps lists them in the manifest key `apps` (`base`, `fleet`); the module's own folder then holds only the manifest and shared files.

## 2. Folder layout and names

The layout and naming rules are in [`docs/coding-guidelines.md`](../coding-guidelines.md), sections 2 to 4. In short:

```
my_addon/
  __init__.py
  __manifest__.py
  apps.py
  README.md
  extensions.py          what you add to other modules' models (section 4)
  schedules.py           the scheduled jobs the module owns (section 8)
  shell.py               what you add to Attention, the search and the pinned pages (section 8)
  api_names.py           the names of your choices in the OpenAPI file (section 8)
  models/                one file per model (a test checks it)
  views/                 <model_name>_views.xml, <module>_menus.xml
  security/              ir.model.access.csv, <model_name>_security.xml (record rules),
                         <app>_permissions.xml (section 7)
  data/                  <model_name>_data.xml, accounts_rolecapability_data.xml
  controllers/           <module>.py, or <that module>.py to extend a controller
  static/description/    index.html, icon.svg
  static/src/            browser code (section 10)
  tests/                 test_<feature>.py
```

- Only `[a-z0-9_]` in file names. `<model_name>` is the app label and the lower-case Django model name joined by `_`: `tenancy.Client` is `tenancy_client`, and a file named after a model uses the same form (`tenancy_client_views.xml`). In `<app>_permissions.xml`, `<app>` is the module's name for a one-app module.
- Record ids follow the table in section 4 of the coding guidelines: `<model_name>_view_form`, `<model_name>_action`, `<model_name>_menu`, `<model_name>_rule_<who>`, `<model_name>_<natural key>` for data, and `shiso_permission_<key>` for a permission. A test (`platform/tests/test_naming.py`) fails on a file or id that breaks the table.
- Create only the folders you need. Never create empty ones.
- Every core module has `README.md`, `static/description/index.html` and `static/description/icon.svg` (`platform/tests/test_modules.py` checks core). Give your add-on the same.
- A model's `models/` folder is a package: `models/__init__.py` holds imports only, and each other file holds exactly one model (`platform/tests/test_module_layout.py`).
- Field names follow Django, not Odoo: `client`, not `client_id`; `targets`, not `target_ids`. This is the one stated naming difference.

## 3. The manifest

Required keys (missing one stops start): `name`, `version`, `summary`, `author`, `license`, `depends`, `contract`.

| Key | Rule |
| --- | --- |
| `name` | Must equal the folder name. |
| `version` | Five numbers, `0.0.1.0.0`. The first two must be the SHISO series (`0.0` today). |
| `contract` | Must be `1`. |
| `depends` | A list of module names. |
| `apps` | Optional. Folder names of the Django apps, for a module with several. Without it the module folder is the one app. |
| `data` | XML and CSV files, in the order they load. Each file must exist and lie inside the module's folder, not in `__pycache__`. Order inside the list matters (section 5). |
| `assets` | Browser files, in Odoo's shape (section 10). |

There is no `permissions` key: permissions are declared in an XML file listed in `data` (section 7).

Odoo's other common keys are accepted and ignored: `category`, `website`, `images`, `installable`, `application`, `auto_install`, `external_dependencies`, `maintainer`, `price`, `currency`, `live_test_url`, `description`, `sequence`, `demo`. A key the loader does not know (`web` and `permissions` are two) stops start and names the key.

The manifest of the template:

```python
{
    "name": "my_addon",
    "version": "0.0.1.0.0",
    "summary": "One line that says what this add-on does",
    "author": "Your name",
    "license": "LGPL-3.0-only",
    "depends": ["base"],
    "data": [
        "security/my_addon_permissions.xml",
        "data/accounts_rolecapability_data.xml",
        "views/tenancy_client_views.xml",
    ],
    "contract": 1,
}
```

Order in `data`: permissions, then the data that names them, then views.

A key written twice stops start (a plain Python dict would keep the last one without a word).

## 4. Models and `_inherit` (`Extends`)

In Odoo a module adds fields and methods to a model with `_inherit`. SHISO does it with `extensions.py` at the module root. Each class inherits `Extends` and names the model in `_inherit` (code in `platform/base/inheritance.py`).

A real one, from `platform/fleet/extensions.py`:

```python
from mail.thread import MailThread


class HostThread(MailThread):
    _inherit = "agents.Host"
    tracked_fields = ("name", "location", "provider", "state")

    def track_subtype(self, changed):
        return "agents.host.state" if "state" in changed else super().track_subtype(changed)
```

`MailThread` is an `Extends` that gives the model messages and followers. This class adds its own rule: a change of `state` is told to the followers of that subtype, and `super()` answers for every other change.

- **The model name** is `app_label.ModelName` (`tenancy.Client`). The model must belong to your module or to a module you depend on. Otherwise start stops, naming your module.
- **Method override.** Write the method and call `super()` (plain Python `super()`). It reaches the model's own code. Several modules that override one method chain in a fixed order: dependency order, then module name, and the later module runs first. There is no hook list to register in.
- **Computed field, not stored.** Decorate a classmethod with `@computed(...)`. The method name is the field name. It receives every record of the page at once and the request, and returns `{pk: value}`:

  ```python
  @computed(schema={"$ref": "#/components/schemas/Observation"})
  def observation(cls, records, request):
      ...
      return {env.pk: value for env in records}
  ```

  `schema` is the OpenAPI schema of the value. `detail_only=True` shows it on the detail only. It is read only on the list, detail and write serializers. It is not searched, sorted or written.
- **Stored computed field.** `@computed(store=True, depends=[...], field=<Django field>)`. The method is named `compute_<field>`, gets `request=None`, and the field becomes a real column. `makemigrations` writes the column into your module's migrations. After a save or delete of a model on a `depends` path, the rows are recomputed in the same transaction. Real example: `Host.sole_client` and `client_count` in `platform/discovery/extensions.py` (`depends=["resources.environment.client"]`).
- **Stored field on a model's own class.** The same decorator works inside the model, with no extension: `Operation.status` in `platform/fleet/operations/models/operation.py` is `@computed(store=True, depends=["state"], field=models.CharField(...))`. A `depends` path with no hop (`["state"]`) watches the model's own saves. Its column belongs to the migrations of the module that owns the model.
- **How a status looks.** `status_look` on a model says how a value is drawn, on every screen: `status_look = {"state": {"open": ("danger", "warning"), "closed": ("success", "check")}}`. The outer key is the field, a computed one too; the inner key is the stored value or the word the field gives; then come the tone (`neutral`, `info`, `success`, `warning` or `danger`) and the icon (a name in `web/src/components/views/Icon.tsx`). The word is the label of the choice; for a value that is not a choice, add the word as a third item. To change a look or add one, put a `status_look` with only those values in your extension of the model: it is laid over the model's own, and the last module wins. In Python, `look("agents.Host", "card_status", "offline")` from `base.view_engine.looks` gives the word, tone and icon; do not read the model's table, which misses the extensions. A value without a look is drawn grey.
- **Who gets a field.** `groups="administrator"` or `groups="permission:level"`, the same "who" value as the access CSV (section 6). People who do not pass do not get the field in the API or the views. The template's `project_count` uses `groups="see_project_count:all"`, a permission it declares itself (section 7).
- Differs from Odoo: no `fields.Char()` on the class, no `compute=` argument and no `@api.depends`. Plain fields (a new column on an existing model) are only possible through a stored computed field.

### A model of your own

A new model is a normal Django model in `models/`, with its own migration. To serve it, add these:

1. The model, imported in `models/__init__.py`:

   ```python
   from django.db import models


   class Machine(models.Model):
       client = models.ForeignKey("tenancy.Client", on_delete=models.PROTECT)
       name = models.CharField("Name", max_length=100)
   ```

2. Its model API in `api.py`: hand-written serializers and one `ModelAPI`. `model_viewset` builds `/api/v1/models/my_addon.machine/` from it (`platform/base/view_engine/model_api.py`).

   ```python
   from rest_framework import serializers

   from base.view_engine.model_api import ModelAPI, model_viewset
   from my_addon.models import Machine


   class MachineSerializer(serializers.ModelSerializer):
       class Meta:
           model = Machine
           fields = ("id", "client", "name")


   MACHINE_API = ModelAPI(
       model="my_addon.Machine",
       list_serializer=MachineSerializer,
       detail_serializer=MachineSerializer,
       ordering=("name", "id"),
       ordering_fields=("id", "name"),
       search_fields=("name",),
   )
   MachineViewSet = model_viewset(MACHINE_API)
   ```

3. In `apps.py`, import `api` inside `ready()`, so that the registration runs.
4. A `list`, a `form` and a `search` view, a window action and a menu (section 5). A model without screens passes `declared=False` to `ModelAPI` and `standalone=True` to `model_viewset`.
5. Access rows for `my_addon.model_my_addon_machine` and, unless everybody may see every row, record rules (section 6). Without a row that grants it, nobody can read the model.

A real one: `REPOSITORY_API` in `platform/source/api.py`, with `platform/source/apps.py`, `views/` and `security/`.

## 5. Views, actions and menus in XML

The files are listed in the manifest `data`, read in that order at start, and kept in memory. Nothing is stored in the database. A mistake stops start with `module/path.xml:line`.

What is the same as Odoo: the `<odoo>` wrapper, `<record model="ir.ui.view">`, `<record model="ir.actions.act_window">`, `<menuitem>`, `ref=`, `inherit_id`, `xpath`, `position`, `<attribute>`. `<data noupdate="1">` is accepted and flattened.

What is different:

- **Model names** are `app_label.ModelName`: `tenancy.Client`, not `tenancy.client`.
- **A model has exactly one `list`, one `form` and one `search` view and one window action.** `card` and `workspace` views are optional.
- The node key is the `name` attribute. Two nodes with the same `name` in one view are refused. A `key` attribute is refused.
- **SHISO-only tags:** `smart_button`, `card`, `workspace`, `group_icon`. SHISO-only attributes include `create_label` and `route_field` (the output field with the address a row opens, for a list whose rows are about other records) on `<list>`, and `widget="line_table"` and `widget="statusbar"` on fields. An unknown tag, attribute or widget is refused.
- **`invisible`** is an Odoo domain: `invisible="[('state', '=', 'done')]"`. Several terms must be joined with `&` or `|`. It is the only way to hide a node on a condition: there is no `states` attribute and no `attrs`. The domain reads the record's fields, including computed ones (`can_revise` in `platform/fleet/operations/views/operations_operation_views.xml`).
- **`groups`** works on any view node and on `menuitem`. Its value is the "who" of the access CSV: `administrator`, `everywhere` or `permission:level` (`adopt_inventory:assigned`). The server sends the node only to a person who passes, so everyone else never receives it. Not a list of groups as in Odoo: there are no groups. On a `menuitem` whose action has no model it takes the same value; on one whose action has a model it is refused, because the access rows decide who sees it (section 6).
- **`line_table`** is the field widget for a list of rows inside a form (`<field name="contacts" widget="line_table" singular="person" block="1"/>` in `tenancy_client_views.xml`). With `readonly="1"` it shows a table from the serializer's columns and no inputs, as the Modules form does for "What it changes".
- **`related_records`** lists the records of another model that belong to this one, on a page of the notebook: `<field name="id" readonly="1" widget="related_records" route="/repositories" target_filter="project"/>`. `target_filter` is a filter of that model's API, and `ordering` one of its orders. A row reads as that model's card, so it needs one; with `table="1"` the tab shows the columns of its list instead. A list whose records have no page of their own names, with `route_field`, the field with the address a row opens. `create="1"` adds an Add button for whoever may create such a record, and `help` says what to add while there are none. Example: `platform/source/views/tenancy_project_views.xml`. **`copy_clipboard`** shows a value with a button that copies it.
- **Ids** follow the table in the coding guidelines (section 4 there): `tenancy_client_view_form`, `tenancy_client_action`, `tenancy_client_menu`; an inheriting view is `<model_name>_view_<type>_inherit_<your module>`.

### Inheriting a view

Set `inherit_id` to a view of a module you depend on (use `module.id`), and put changes in `<data>`:

```xml
<record id="tenancy_client_view_form_inherit_my_addon" model="ir.ui.view">
  <field name="inherit_id" ref="base.tenancy_client_view_form"/>
  <field name="arch" type="xml">
    <data>
      <xpath expr="//group[@name='contact']" position="inside">
        <field name="project_names" string="Projects" readonly="1"/>
      </xpath>
      <field name="slug" position="attributes">
        <attribute name="string">Short name</attribute>
      </field>
    </data>
  </field>
</record>
```

`<field name="slug" position="after">` is the shorthand: it matches the first node with that tag and those attributes. Positions are `inside`, `before`, `after`, `replace` (no children deletes the node) and `attributes`. A change that matches nothing stops start. `mode="primary"` is not supported. Order: modules by dependency then name; inside a module, by the order of `data`, then of the file. List your inheriting view files after any file they depend on.

Real examples: `platform/discovery/views/accounts_role_views.xml` (adds columns to the role list), `platform/discovery/views/tenancy_project_views.xml` and the template's `views/tenancy_client_views.xml` (a field with `invisible`). More cases are in `platform/base/tests/test_xml_views.py`.

### Menus

`<menuitem id="menu_backup" name="Backups" sequence="50" web_icon="database"/>` with no `parent` is an app: it has a tile on the home menu (`/home`), and the header shows its menus while one of its pages is open. An item has a `parent` app and an `action`. `web_icon` is a Lucide name and belongs on the app and on a page of Settings, whose list on the left draws it (without one, a box is drawn). The key is the full id with the module (`base.menu_fleet`), so an add-on cannot clash with a core one. Put an item in another module's app with `parent="base.menu_fleet"`; hide a core menu from an add-on with `<menuitem id="base.tenancy_project_menu" active="False"/>`.

```xml
<menuitem id="menu_backup" name="Backups" sequence="50" web_icon="database"/>
<menuitem id="backup_backup_menu" name="Backups" parent="menu_backup" action="backup_backup_action"/>
```

A menu with a `parent` app and no `action` is a heading (Odoo's App > Configuration): the items whose `parent` it is are drawn under its title in the app's header. It sits directly under an app, and is not sent to a person who sees nothing under it, nor to anybody while no module puts an entry under it. Put an item under another module's heading with its full id, `parent="monitoring.menu_alerts"`; `active="False"` on a heading hides its items too.

```xml
<menuitem id="menu_configuration" name="Configuration" parent="menu_backup" sequence="90"/>
<menuitem id="backup_destination_menu" name="Destinations" parent="menu_configuration" action="backup_destination_action"/>
```

Not in this version: `bulk`, `opens_in`, `priority`, `mode="primary"` and translations.

## 6. Access

### The access CSV

`security/ir.model.access.csv`. The columns are Odoo's, with `group_id` replaced by `permission` and `level`:

```
id,name,model_id:id,permission,level,perm_read,perm_write,perm_create,perm_unlink
access_client_everyone,Clients: everyone signed in reads,base.model_tenancy_client,,,1,0,0,0
access_client_administrator,Clients: administrators write,base.model_tenancy_client,administrator,,1,1,1,1
```

- `model_id:id` is `<module>.model_<app>_<model>`: `base.model_tenancy_client`, `fleet.model_operations_operation`. The loader makes one for every model. The plain form `tenancy.Client` is refused.
- **"Who" (`permission` column).** Blank: every signed-in person. A permission name (`view_inventory`, or one your module declares in section 7): people who hold it. `administrator`: administrators only. `everywhere`: whoever's access has no limit of place (today administrators); it takes no level.
- **`level`.** The least level of that permission that counts (`assigned`, `all`). Required with a permission name. Refused with a blank permission, `administrator` or `everywhere`. A row that names a permission also limits writing: to change or delete a record of a client, one access of the person must both give the permission and cover the record.
- `perm_*` are `1` or `0`.
- Rows add up as in Odoo: a person may do something when any row that grants it matches. A model whose API is `governed` and has no granting row gives no access, administrators included.
- Differs from Odoo: no groups. The "who" is a permission with a level, `administrator` or `everywhere`.

### Record rules

`security/<model_name>_security.xml`, `ir.rule` records, id `<model_name>_rule_<who>`:

```xml
<record id="tenancy_client_rule_user" model="ir.rule">
  <field name="name">Clients: what a person's grants reach</field>
  <field name="model_id" ref="base.model_tenancy_client"/>
  <field name="domain_force">[('id', 'in', client_ids)]</field>
  <field name="groups">user</field>
</record>
```

- `domain_force` is an Odoo domain, read as data and never run. Allowed: lists, tuples, strings, numbers, `True`, `False`, `None`, `&`, `|`, `!`, and the person values `user_id`, `client_ids`, `project_ids`, `environment_ids`, `granted_client_ids`, `granted_project_ids`. Anything else (a function call, `user.id`, an unknown name or field) stops start. There is no `user` or `company_ids`.
- The domain language includes `any` and `not any` with a sub-domain on the related model, and dotted paths (`('source.environment_id', 'in', environment_ids)`).
- `groups` is blank (a global rule), or a comma list of `user` (every signed-in person), `administrator`, `everywhere`, or `permission:level`.
- **How rules combine, as in Odoo.** Every global rule applies (AND). The group rules that match the person widen each other (OR). The two results are ANDed. A person in no matching group gets the global result only. A model with no rule shows every row. An add-on narrows a model with a global rule and widens it with a group rule.
- A record rule is for security only. "Which rows a list shows" belongs to the model API or a filter.
- Python is for what a table cannot say, such as a rule that depends on a record's state.

## 7. Permissions

A module declares its permissions as `shiso.permission` records in `security/<app>_permissions.xml`, listed in its manifest `data`. Core does it in `platform/base/accounts/security/accounts_permissions.xml`, discovery in `platform/discovery/security/discovery_permissions.xml`, and the template in `security/my_addon_permissions.xml`:

```xml
<record id="shiso_permission_see_project_count" model="shiso.permission">
  <field name="key">see_project_count</field>
  <field name="name">See project counts</field>
  <field name="help">Shows the number of projects on a client.</field>
  <field name="group" ref="base.shiso_permission_group_projects"/>
  <field name="levels" eval="['all']"/>
  <field name="shown" eval="True"/>
</record>
```

- `key` is the stored key and what the access CSV, `groups` and `@computed(groups=...)` name. `group` is a heading of the role form (`shiso.permission_group`, declared in `base`: `projects`, `backups`, `administration`); `levels` lists the levels the permission accepts, from the ones declared once in `base` (`request`, `assigned`, `assigned_nonprod`, `assigned_readonly`, `sanitized`, `all` and others; `none` is always allowed). The level "All" reads "Everything the person has access to."; a permission that reaches further (every server, say) says so in `all_help`. `shown` puts it on the role form; a permission no built feature reads stays hidden.
- The records are read at start and kept in memory, like views. They are not stored, and the data loader skips them. Only the grants stay in the database.
- The role form is generated from the records (`<permissions/>` in `accounts_role_view_form`), so a shown permission appears under its heading with no view change. To add a column to the role list, inherit `base.accounts_role_view_list` as discovery does.
- **Default levels** are `accounts.RoleCapability` records in your own `data/accounts_rolecapability_data.xml`, inside `<data noupdate="1">`, so an administrator's later edits are never overwritten. Roles are `base.accounts_role_administrator`, and the other core roles in `platform/base/accounts/data/accounts_role_data.xml`.
- A mistake (unknown level, repeated key, permission without a heading, default for an unknown role or permission) stops start with `module/path.xml:line`.
- Of the core permissions, `view_inventory` and `approve_prod_change` are declared in `base`, `view_logs` in `fleet`.

## 8. Data files, external IDs and `noupdate`

Data files hold seed data. They go in the manifest `data` after the views and use the `<odoo>` wrapper. The tag and attribute rules:

```xml
<odoo>
  <data noupdate="0">
    <record id="audit_auditeventtype_discovery_proposal_accepted" model="audit.AuditEventType">
      <field name="action">discovery.proposal_accepted</field>
      <field name="detail_keys" eval="['changes', 'kind', 'name']"/>
    </record>
  </data>
</odoo>
```

(From `platform/discovery/data/audit_auditeventtype_data.xml`; the real list of keys is longer.)

- A `<field>` takes its value from the text, from `ref` (an external id, for a foreign key) or from `eval`. `eval` is `ast.literal_eval`: a plain literal only, never code.
- Every record has an external id `module.id`, kept in the `ExternalId` table. Ids are local to a module.
- On load, a record with no external id is matched to a row by the model's `natural_key_fields` (a model's `also_same(values)` may name more rows that stand for it: one email channel is enough; put such a record under `noupdate="1"`, or it changes the row an administrator set up); with no match it is created. A record with an external id is brought up to the file at every upgrade, only in the fields the file names, unless it is under `noupdate="1"` (on `<data>` or `<record>`): those are created once and left alone.
- Data loads right after `migrate`, not when the app starts. `<delete>` is not supported.
- A setting (`configuration.Setting`) needs a `help`: whole sentences, at most 320 characters, on one line. Its file never names `value`: an administrator chooses that. So leave it out of `noupdate="1"`; a new text, range or default then reaches every installation, and a chosen value stays. A secret does not belong in a setting: administrators read every value, and the audit log keeps the old and the new one.
- A setting with a `section` stands on a page of Settings, not on Configuration, and each section needs exactly one page, or SHISO does not start. The page is data: an `ir.actions.client` with the tag `settings_section`, the path `/settings/<section>` and the context `{'section': '<section>'}`, and a `menuitem` for it under `base.menu_settings_projects` with `groups="administrator"` (`source/views/source_menus.xml`). The page draws the settings under their `heading`, in the order of `sequence`; you write no browser code. A page cannot show a setting with `environment_types` yet.
- A setting with `levels` (`client`, `project`, `environment`, `server`) can have a value of its own on those records; it also needs a `section`. Its fields are then in the API of each such record and in `/api/v1/settings/<section>`, for administrators only, and you write no code for them: `backup.keep_days` is the field `backup__keep_days`. The form of each such record shows them in its last tab, Settings, where the view has `<settings/>`. A release that narrows the limits of such a setting brings a migration that moves the values already stored, own values too, inside them. Read it with `settings_value(key, record)`: the nearest value counts, in the order environment, server, project, client, everybody.
- **Which server is meant.** An environment can run on several servers. If your setting has the level `server` beside another one, override `setting_servers` in your extension of `tenancy.Environment`: `return {**super().setting_servers(), "backup.memory_mb": server_of}`, where `server_of(environment)` returns the server or `None`. Without it the setting is not loaded.
- **Rules beyond the type and the limits.** In the `ready()` of your app, `register_check(key, check)` from `base.configuration.services` adds one. `check(raw, record)` raises `ValueError` to refuse a value; `record` is the one that is to have it, `None` for the value of everybody. `register_overruled(key, by)` shows a notice on both settings while `key` is longer than `by`, and refuses nothing.
- Audit event types are data: each module lists its own in `<model>_auditeventtype_data.xml`.

### Scheduled jobs

A module lists the jobs it owns in `SCHEDULES` in a `schedules.py` at its root, as `extensions.py` lists its extensions. The worker creates one Temporal Schedule for each; nothing else creates a schedule. A job that prunes a table is `prune("prune_<table>", timedelta(...), run="<module>.retention.prune_<table>", days="<setting>")` from `base.scheduling`; `manage.py prune prune_<table>` runs it, calling `run(batch_size=..., dry_run=..., days=...)`. A job that is no prune is `command_job("<command>", timedelta(...))`: it runs your `manage.py <command>`, and switching the prunes off does not stop it. If the table is append-only for the runtime role, add `role="prune"` (the prune worker runs it, with the password of that role; the role `backup`, which gets the recovery key, is for SHISO's own modules; that prevents mistakes, and is no protection against a hostile add-on, because every installed add-on is loaded where that key is), delete with `retention.delete_in_batches(..., protected=True)`, and give the table a `BEFORE DELETE` trigger named `shiso_keep` that enforces the period in the database (`base/audit/migrations/0005_keep_rules.py`); the role `shiso_prune` then gets `SELECT` and `DELETE` on it. A migration takes `UPDATE`, `DELETE` and `TRUNCATE` on an append-only table from `shiso_app` (`fleet/operations/migrations/0001_initial.py`), and the table joins the list in `deploy/dev/postgres-init/02-shiso-roles.sh` and `APPEND_ONLY` in `platform/tests/test_prune_role.py`. A rule may only go by columns `shiso_app` cannot change. A migration that drops a `shiso_keep` trigger calls `shiso_prune_grants()` after it. Scheduled work runs as the system actor, `base.accounts.services.system_actor()`, never as a person. Every table that grows with use needs a prune and a retention period: `platform/tests/test_tables_that_grow.py` lists them and fails for a table in neither list.

A command may run for 29 minutes; `limit=timedelta(hours=6)` gives it more. In `command_job`, `failed_action="<module>.<what>_failed"` names the audit event written when it fails; declare that type in the module's `audit_auditeventtype_data.xml` with the detail keys `command` and `reason`. A command that runs for long must bear three things:

- It is started again from the beginning when its worker dies, at most three times in all, with the time that is left of the limit.
- A second run may start beside the first: a killed worker, or a lost sign of life, does not stop the command that already runs. Take a lock of its own (`pg_try_advisory_lock`) where two at once would do harm.
- Past its limit its worker kills it at once: it cannot tidy up, and programs it started itself go on. A command whose worker died goes on without a limit. The next run must cope with what is left behind.

Most jobs need nothing else. A module that needs a workflow of its own adds two files at its root:

- **`job_workflows.py`** holds the workflow classes (`@workflow.defn`). Temporal loads this file again in a sandbox, so it imports only `temporalio`, the standard library and `base.runner.names`, and calls activities by name.
- **`jobs.py`** holds the activities, which may use Django, and two lists, `WORKFLOWS` and `ACTIVITIES`. Put `_db` from `base.runner.errors` around an activity that uses the database, and raise `_non_retryable(...)` from there for an error that a second attempt would not mend. Give each activity a name no other module uses (`@activity.defn(name="<module>_<what>")`).

The main and the background worker read `jobs.py` at their start; the web process never does. Example: `platform/base/jobs.py`. A `ScheduledJob(..., workflow="<name>")` in `schedules.py` runs the workflow on a timetable.

### An operation, and a job that runs for hours

Work that a person starts on a page is an operation, with its history row and its audit events. Describe it as an `Action` (`platform/fleet/operations/actions.py`) and add it in your app's `ready()` with `register("<module>.<what>", action)`. A name that another module has stops the start.

With `runs_plan=True` the worker hands the steps of your `plan` to the server's agent, one after the other. A step that starts a job of hours says how it is watched:

```python
"watch": {"task_type": "core.backup.status", "longest_seconds": 22_200, "gap_seconds": 300}
```

- The start answers `result` `started`, `invocation_id` and `cursor`. SHISO then asks with `task_type`, first after 10 seconds, then less often, up to `gap_seconds`. The answer has `state` (`running`, `done`, or another word for a failure), `invocation_id` and `cursor`. Only `done` is a success. The task type must be one that changes nothing (`OBSERVATION_TYPES`).
- The operation holds the resource of the step until the end is known. A restart of the agent, of SHISO or of the server changes nothing: the next question finds the result. After `longest_seconds` without an end the operation needs attention, and the resource waits for a person.
- `cancel_task` in the `Action` is the task type that asks the running job to stop. Whoever has the action's `capability` may then cancel; the operation says "Cancelling", and the end of the job decides. Without it a running operation cannot be cancelled.
- `check_answer` in the `Action` is a function that looks at each of those answers when it arrives: it gets the answer and returns what SHISO may store, with `state`, `invocation_id` and `cursor`, or raises `ValidationError`. Use it when the job can write texts that a customer decides. Of an answer it refuses nothing else is stored: an end counts as a failure, and a job that still runs is asked again. It must decide by the answer alone, because an agent may send the same one twice. The start's own answer does not go through it.
- In `plan` check that what the arguments name belongs to the targets: the person's rights were checked on the targets only.

Nothing of this needs a workflow or a table of your own. An operation that does need its own workflow names it in the `Action` (`workflow=`), and the workflow closes the operation with the activity `finish` (example: `platform/source/operations.py`, `jobs.py` and `job_workflows.py`).

### Attention, search and pinned pages

A module lists its parts of the shell in a `shell.py` at its root. The dataclasses are in `platform/base/shell_parts.py`; the lists are read once per start, in dependency order. Real examples: `platform/base/shell.py` and `platform/fleet/shell.py`.

- **`ATTENTION`**: one `AttentionSource` for each source of rows. It has a function `items(request, view)` that returns `attention_item(...)` rows, its kinds (`AttentionKind`: key, wording, `URGENT`, `SOON` or `LATER`, and the colour and icon of the wording), and who may see it. That is a `viewset` for the rows of a list: the person must be able to read the list, and `view.get_queryset()` holds only their rows. For something about the installation itself it is a `permission`: `administrator`, or a permission whose only level besides "none" is "all". The number on a client (`attention_count`) comes from the same source: it is the number of its rows, so there is nothing more to write. If the rows are slow to build, add `clients(request, view)`, which gives only the client of each row, once for each pair of row and client. Leave out rows of a kind that the source does not declare: Attention does not show them. When `clients` fails, the number leaves out your rows and the error stands in the log; Attention itself then fails, so that missing rows never look like "all well".
- **`SEARCH`**: one `SearchKind` for each kind of record the global search finds, with its page, its viewset and a `sequence` (base, fleet and discovery use 10 to 60). It searches the fields the viewset's own list search uses.
- **`PINS`**: one `Pin` for each kind of page a person can pin. The kind has at most 10 characters.

Start-up stops and names the module when a source or kind does not say who may see it, or when two modules use the same key. Agent routes are for SHISO's own modules, so an add-on with a `SERVER_ERROR` in its `shell.py` or with a `live_urls.py` stops the start too.

### Names in the OpenAPI file

When a serializer of yours has a field with choices, `ENUM_NAMES` in an `api_names.py` at the module root gives the choices a stable name: enum name to the dotted path of the values. Settings read this file before Django's apps load, so it imports nothing at the top; a function imports what it needs inside. Example: `platform/fleet/api_names.py`.

## 9. Controllers and extending sign-in

Reference: `platform/base/http.py`, `platform/shiso/controllers.py`.

A module's routes that are not model data go in a `controllers/` package (it needs `__init__.py`). A controller subclasses `base.http.Controller` and marks methods with `@route(...)`:

```python
from django.http import HttpRequest, HttpResponse

from base.controllers.accounts import SignIn as CoreSignIn
from base.http import route


class SignIn(CoreSignIn):
    @route("accounts/login/", name="account_login")
    def login(self, request: HttpRequest) -> HttpResponse:
        response = super().login(request)
        context = getattr(response, "context_data", None)
        if context is not None:
            context["signin_extras"] = ["Signed in through the example add-on"]
        return response

    @route("signin-example/status", name="signin-example-status", methods=("GET",))
    def status(self, request: HttpRequest) -> HttpResponse:
        return HttpResponse("example add-on")
```

This is `platform/tests/addons/signin_example/controllers/signin.py`. Its test is `platform/base/tests/test_signin_addon.py`, run with `--ds=tests.signin_settings`.

- **Extending** is subclassing the other module's controller and overriding a method by name. `@route()` with no arguments keeps the parent's path, name and options.
- Two unrelated modules that override the same route are chained through `super()`, in dependency then name order, and start logs a warning naming both.
- A new route path that two unrelated modules both declare is refused, naming both modules.
- Every route goes through the same middleware as every other page, the two-step sign-in gate included. Agent routes (`agent/`) are core only.
- The sign-in page shows the strings in `signin_extras`; that is the extension point `base` offers for sign-in.

## 10. Browser code

The mechanisms are built, but no module uses them yet, so there is no real add-on to copy. The template has no browser code.

- List files in the manifest, in Odoo's shape: `"assets": {"web.assets_backend": ["my_addon/static/src/**/*"]}`. `web.assets_backend` is the only bundle. Each pattern starts with your module's own folder name and stays inside it. `..`, an absolute path, another module's folder or a symlink that leaves the module stops the build. Test files (`*.test.*`) and files that are not `.ts .tsx .js .jsx .mjs .css` are skipped.
- `manage.py build_assets` writes `web/.shiso/assets.json`; the Vite build imports the files. Core declares none.
- **Registries.** `registry.category("fields" | "view_widgets" | "actions" | "systray" | "preferences")` (`web/src/lib/registry.ts`). `add(name, value)` refuses a duplicate name. A `systray` component is drawn in the header, between Attention and the search. Its name is the key of a top-level menu of your module (`mymodule.menu_inbox`); that menu is then no app, and `href`, which the component is given, is the page of its first item. Nobody sees it who does not see the menu. A `preferences` entry has the same kind of name and is a loader of a module with the section as `default` and its read as `query`; it is drawn on Preferences for who sees the menu.
- **`patch(target, {...})`** (`web/src/lib/patch.ts`) changes a class through its prototype, or an object. Call the original with `super.method()`. It returns an unpatch function. Function components cannot be patched: replace them through their registry entry.
- **A screen component** (a whole view or page) is not patched: replace its registry entry with a wrapper around the original. `patch()` is for classes and plain objects such as services and helpers.
- **`widgets.json`.** The build writes `web/dist/widgets.json`, the names registered in `fields` and `view_widgets` by core and by your files (a literal `fields.add("name"` or `registry.category("fields").add("name"`; a name built at run time is missed). The server reads it: a view that names a widget no source registers stops start with `path:line`. Where no build exists (development, tests) it reads the committed `web/widgets.generated.json`, which has core's widgets only, so an add-on's widget is known to the server only after a build that includes its files.
- There is no event hook and no host API global.
- `scripts/apply_modules.sh` runs the build when it installs, disables or deletes a module (section 1). After you change the browser code of an installed module, build again yourself: `manage.py build_assets`, then `npm run build` in `web/`.

## 11. What the Modules screen shows about your module

Settings, Modules (administrators only) lists every module found, core and add-on. Nothing is declared by hand for it: the loader works the page out from your files, and no module code runs to do it (`platform/base/modules/changes.py`).

- **List and form:** name, summary, version, author, licence, origin (core or add-on), state and `depends`. Install, Disable and Delete record the wanted state and show the plan (the modules to install, the modules that depend on yours, the tables a Delete would drop); core modules offer neither Disable nor Delete. `scripts/apply_modules.sh` applies the change (section 1).
- **Description page.** `static/description/index.html` is shown in a sandboxed frame: no script runs, and the page may load only images (`.png .jpg .jpeg .gif .webp .svg`) and style sheets (`.css`) from its own `static/description/` folder. Write plain HTML and CSS.
- **"Changes in other modules"**, one line each: fields and methods you add to another module's model (`extensions.py`), views and menus you inherit or change, controllers you extend, access rows, record rules and permissions you add, ready-made records of the `accounts` models (a role, a permission of a role), and browser changes (a widget you register in any registry, the target of each `patch()`). The browser lines come from `web/dist/browser-changes.json`, written by the web build; without a build one line says they are known after the next build.
- **"Needs your confirmation"**, the same lines flagged as security: an access row or record rule on another module's model, a permission you add, ready-made records of the `accounts` models (one line for each model, with their number), a `groups` change on another module's menu, any class with `_inherit` on an `accounts` model (user, grant, role), an extension of a sign-in controller (`SignIn`, `Accounts`), a route under `accounts/`, `setup/` or `invite/`, a route SHISO or another module answers already, and a `patch()` of `signIn` or `SessionClock`. So do a data record that writes anew a setting of SHISO that protects sign-in, approvals, backups or its own server, and any class with `_inherit = "configuration.Setting"`. A route that only may cover such a page (a pattern) reads "may take over". Two more kinds are looked for in every Python file outside `tests/`:
  - **What signs a person in:** `login` and `alogin` of `django.contrib.auth`, its `LoginView`, the session key of the signed-in person, the signal `user_logged_in`, the sign-in of allauth, and `settings.MIDDLEWARE` and `settings.AUTHENTICATION_BACKENDS`. The line reads "may change sign-in". A page of your own that signs a person in goes past the two-step code, unless you ask for it yourself.
  - **What changes SHISO while it runs:** something set on a class, function, list or setting you import from SHISO, another module or a library, as `User.has_perm = mine`, `setattr(User, ...)`, `User.add_to_class(...)` or `settings.X = ...`. The line reads "changes SHISO while it runs". A signal receiver with `sender=User` (or another `accounts` model) reads "runs its own code when Users change". Use the ways of sections 4, 5 and 9 instead: they survive an upgrade.
- **The list is help, not a wall.** An installed add-on is code that runs inside SHISO, with all that SHISO may do. SHISO reads the files; it does not run them and does not lock anything up. These things give no line:
  - what is found or set in a roundabout way: something of SHISO under another name (`P = SignIn`, then `P.login.func = mine`), `setattr` on a name that got its value in a loop or from a function, a module or a name looked up from a text (`import_module`, `getattr`), code made at run time;
  - what a library does that the add-on brings or calls, and compiled files;
  - a migration or a data file that writes people, roles or grants, and a signal receiver without a `sender`;
  - what the add-on's own pages, jobs and methods do with the records they reach.

  So the question at Install says it too: install an add-on only if you trust its author.
- **Write it plainly.** Where a controller or an extension cannot be followed, the list says "may change sign-in", or "may change how records work: SHISO cannot tell which". To keep these lines away:
  - build a class directly on the class you import, and name the model straight in it: `_inherit = "tenancy.Client"`, once;
  - use `route` directly, as `@route("...")` or `x = route("...", view=...)`, not through another name, a list or `partial`;
  - write an address as plain text that does not begin with a parameter.
- Both lists are read from the add-on's files before it is installed, without running its code, and shown again when an administrator presses Install. What a module it needs asks for stands there too, with "(from that module)", when that one is installed with it. "Needs your confirmation" is not shown on an installed module.
- An add-on that brings browser files shows one line there, "may change the browser code", until the web build has read them.
- Files that cannot be read stop the install, with the reason beside the button. When a file of the add-on changes between the confirmation and the apply step, SHISO asks again.
- A module that changes nothing in another module shows an empty list. The template, for example, shows its field, view and permission.

## 12. Tests and checks

A module keeps its tests in its own `tests/` folder, named by feature (`test_menu_visibility.py`). Each rule has a test that fails when the rule breaks; write the failing test first. These checks run on the whole tree and every loaded module is in scope:

- the module import check (`platform/tests/test_module_imports.py`);
- the layout test (`platform/tests/test_module_layout.py`);
- the naming check for file names and record ids (`platform/tests/test_naming.py`);
- `ruff`, including the complexity limit C901 at 10;
- `mypy`;
- `makemigrations --check`.

A module that adds a stored computed field or a model needs its migration committed.

## 13. A worked example

A small add-on, `client_projects`. It shows the number of a client's projects on the client form, for people who hold its own permission, and answers one route. It depends only on `base`. The first part is the template as it is; the route and its test are the only new code.

**Step 1. The folder.** Copy [`template/`](template/) to a folder named `client_projects`. Replace `my_addon` with `client_projects` everywhere: the manifest `name`, the class in `apps.py` (`ClientProjectsConfig`, `name = "client_projects"`), the README, `static/description/index.html`, the view id (`tenancy_client_view_form_inherit_client_projects`) and the file names that carry it, and the class in `extensions.py`. Add the parent folder to `SHISO_ADDONS_PATH`. It loads once it is installed (section 1); a test loads it without that (step 4).

**Step 2. What the template already does.**
- `security/my_addon_permissions.xml` declares the permission `see_project_count` (section 7), and `data/accounts_rolecapability_data.xml` gives administrators the level `all` by default.
- `extensions.py` adds `project_count` to `tenancy.Client` as a computed field for people who pass `see_project_count:all` (section 4). It asks the database once per page.
- `views/tenancy_client_views.xml` adds the field to the contact group of the client form, hidden when the count is 0 (section 5).

**Step 3. A route.** `client_projects/controllers/client_projects.py` (add an empty `controllers/__init__.py` so the package is found):

```python
from django.http import HttpRequest, HttpResponse

from base.http import Controller, route


class ClientProjects(Controller):
    @route("client-projects/status", name="client-projects-status", methods=("GET",))
    def status(self, request: HttpRequest) -> HttpResponse:
        return HttpResponse("client_projects")
```

**Step 4. A test.** In `client_projects/tests/test_client_projects_route.py`, model it on `platform/base/tests/test_signin_addon.py`: a settings module like `platform/tests/signin_settings.py` that sets `SHISO_ADDONS_PATH` to the parent of your folder and `SHISO_LOAD_ADDONS` to `all` (load every add-on found, for tests only; a real installation refuses it), then log in with a developer and expect `200` from `/client-projects/status`, and a `302` to the two-step setup for an administrator without it.

**Step 5. Checks.** Run ruff, mypy, `makemigrations --check` and the whole-tree tests of section 12. Then install it (section 1) and open Settings, Modules, `client_projects`: the form lists the field, the view and the permission under "Changes in other modules" (section 11).

Not covered here: changing core beyond extensions, views, rules and controllers, and a browser widget (section 10 lists the mechanism; no sample yet).

## Known differences

- A broken add-on is not switched off by itself: a broken module on the path stops start, installed or not. The Modules screen records Install, Disable and Delete; `scripts/apply_modules.sh`, run by hand, applies them.
- A permission the module changes (not adds) is not detected on the Modules screen: the files have no way to change another module's permission.
- An add-on's browser widget is known to the server's view check only after a web build that includes its files (section 10). Without a build, a view that names it is refused.
- `makemigrations` writes a stored computed field's column into the migrations of the module that declares it, not of the model's app (section 4).
