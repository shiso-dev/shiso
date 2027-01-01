# Changelog

What changes in SHISO, written for the person who runs it. The form is [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [Semantic Versioning](https://semver.org/). The list starts with the first release.

Each release can have these parts: Before you upgrade (steps by hand, and versions to stop at on the way), Added, Changed, Deprecated, Removed, Fixed, Security. A release with a Security part is a security release.

## [Unreleased]

### Before you upgrade

- Everybody now needs two-step sign-in, and a list of roles typed into Who must use two-step sign-in is replaced. Until a person has set it up, they have no rights and get no alerts, approvals they gave do not count, and the API tokens of their service accounts reach nothing. Let people set it up before the upgrade, under Preferences. After the upgrade the filter "Two-step sign-in not set up" in the list of people shows who has not.
- SHISO has one more program to run: `manage.py run_background_worker`. Start it beside `manage.py run_worker`, with the same settings, when you start the new release. It gets no password that `run_worker` does not have, and opens up to `SHISO_WORKER_ACTIVITY_SLOTS` + 1 more database connections. Without it no server is scanned automatically, and with Monitoring the alert "Job not run in time" opens. What people start works either way. See [the programs of SHISO](docs/admin/processes.md).
- Look at the manifest of every add-on in your add-on folders, installed or not: a data file outside the add-on's own folder now stops the start, with a message that names the add-on and the file. Move such a file into the add-on's folder and write its new path in the manifest, under `data`.
- On a server where a site was removed from the web proxy before this release, only administrators can read the web proxy's log for 30 days from the first complete scan: SHISO did not keep whose site it was. After that other people read the lines written from then on; the older ones stay with administrators.

- The proxy in front of SHISO must send `/api/v1/bus` to the async process (port 8001), as it does with `/agent/v1/logs/`, and wait at least 30 seconds for an answer. Without it the bell still works, but a page shows new notifications only when you open another page or come back to the window.
- Stop every program of SHISO before you update, the web processes too. Run the migrations. Then start the new release, with both workers (`run_worker` and `run_background_worker`): without them no alerts go out, neither by email nor in the app. If old and new programs ran side by side all the same, and somebody changed the address of a mail server or webhook or saved a secret then, enter its password, signing secrets and headers again before you start the workers. To go back to the version before, see [the programs of SHISO](docs/admin/processes.md#going-back-to-the-version-before).

### Added

- A repository can have a trigger link: GitHub, GitLab or a script calls it after a push, and SHISO fetches the new commits at once. See [start a fetch with a trigger link](docs/admin/trigger-link.md).
- Two permissions. **Take over incidents** says who may acknowledge an incident: developers may now, where their access reaches. **Add clients and projects** lets developers and functional consultants add a client or a project, and they get their role on it. Who had Receive alerts changed keeps the right to acknowledge as before. A line of access can be for **Only what they add**, for a person who has no client yet.
- Clients, projects, environments and servers have a tab **Settings**. It shows the settings that may differ there. An empty field shows the value it takes over in grey; a value typed in counts for that record and what belongs to it.
- SHISO downloads restic, the program that sends backups, from its publisher once, and the servers get it from SHISO. The SHISO server needs https to GitHub for it; without internet, add the file with `manage.py get_programs --file`. See [the program restic](docs/admin/allow-backups.md#the-program-restic).
- A bell in the header: who mentioned you, and what happened on the records you follow. "View all" opens your inbox. Opening a record marks what you were told about it as read.
- Emails from the chatter, for a person who chooses **By email** under **Notifications** in **Preferences** (**In SHISO** is how everyone starts). By email, new notifications no longer count at the bell and earlier ones stay. The page shows the address they go to; a person without one cannot choose it. Each email names its author as the sender and the record as the inbox does, holds the text and its files or links to them, and has **Open in SHISO**. Replies are not read, and each email says so. While no outgoing mail server is active, and when an email cannot be delivered, the notification goes to the bell. A person whose email address an administrator changes is told in SHISO. The process that sends email needs the folder of the attached files (`SHISO_FILESTORE_DIR`), else it sends links.
- When an administrator changes an account's email address, the address it had is told by email. One person or service account causes at most 500 chatter emails in an hour (a setting); the others are told in SHISO, and the audit log says so.
- The email queue takes turns between addresses, so many emails to one slow address do not hold up the others, and lets one other email through after five alerts in a row.
- `install.sh --replace`: a server whose agent is broken or removed, or whose key may have leaked, is connected again as the same server, with its history. The old agent is refused from then on. Without `--replace` the installer now stops on a server that is already connected, and names the SHISO it belongs to.
- Backups of an Odoo database. A backup is asked for through the API: there is no page for it yet. It stays on the server where it was made. See [let SHISO back up an Odoo](docs/admin/allow-backups.md).
- The pages of a server and an environment set the server up: a server says whether operations are allowed and shows the line that allows them, and an environment is set up with a check, a text to read and an approval, with two ticks for starting and stopping its Odoo and for reading its log. See [let SHISO deploy](docs/admin/allow-deploys.md).
- The page of a database says until when its Odoo Enterprise is valid, as the last backup found it. For production, Attention says it 30 days before the end, when it has ended, and when Odoo's own weekly check is overdue; for every database, when another one has the same Odoo ID. SHISO only reads this, and never the code of the subscription. It needs an updated agent and a new backup. See [until when Odoo Enterprise is valid](docs/admin/allow-backups.md#until-when-odoo-enterprise-is-valid).
- The Git repositories of a project, on its new tab Repositories. SHISO makes a read-only key for each one, asks who the Git host is before it trusts it, and "Verify" says whether the repository can be read. Git runs in a container of its own, the Git service, where each repository has its own user. See [Git service](docs/development.md#git-service).
- SHISO looks for new commits of each repository every two minutes, or at once with "Fetch now", and keeps its branches and newest commits; the repository shows them on its tab Branches. The tab Code of an environment shows the branch it follows ("Choose branch"), its newest commit and a link to the list Commits. A repository that could not be reached for one day stands on the Attention page.
- `install.sh --approval-key`: at its end the installer asks whether SHISO may work on the server. Only `yes` counts; any other answer leaves a server that is only watched. With `--token-file` it does not ask, and `--allow-jobs` says yes without the question. See [may SHISO work on the server?](docs/agent-install.md#may-shiso-work-on-the-server).
- `shiso-agent job allow server` and `job remove server`: one yes for a whole server, with the key whose orders count there, and one command that takes it back with every job of SHISO's. After a change of the key one command for each server is enough.
- Deploys are set up with a signed order from SHISO, once the administrator of the server has said yes to the whole server (`shiso-agent job allow server`): the server checks which Odoo it is and what its code could reach, and refuses when that belongs to no Odoo. `shiso-agent job allow databases` makes an exception on the server itself. The page for it and the deploy follow in a later version. See [let SHISO deploy](docs/admin/allow-deploys.md).
- A check of a deploy, through the API only for now: for one commit on one environment it says which modules would be updated and installed, what changes on the server and what stands in the way. It changes nothing on the server. A commit may now hold 150,000 files instead of 100,000.
- Backup destinations, through the API only for now: the storage a client's backups will go to, or one for all clients. SHISO tests the storage, and calls it unchangeable only after the storage itself has refused to delete a locked file. Backups cannot be sent there yet.
- Start, stop and restart the Odoo services of an environment, from its page. On production an administrator confirms each one with a sign-in code. The administrator of the server says in the agent's list which services and containers SHISO may touch.
- Ctrl K also finds a setting by its name, for administrators, below the pages.
- A new password that is known from a data leak is refused. To find out, SHISO sends the first 5 characters of the password's SHA-1 hash to the public service Have I Been Pwned (`api.pwnedpasswords.com`), never the password. Without internet access the check is skipped and the page says so. Switch it off with the setting Refuse passwords known from data leaks. See [password rules](docs/development.md#password-rules).

### Changed

- Attention shows one row for one problem, and a failed operation leaves it after a later one of the same kind succeeds on the same targets, or when somebody presses **Dealt with**; the note is shown on its page. The incident of failed operations links to them. The number in the header counts what is urgent and the approvals you may decide.
- The passwords of mail servers and the secrets of alert channels are no longer listed under **Settings > Secrets**. You change them on the mail server or the channel itself.
- Whoever may approve an operation, or asked for it, can read its plan, also without the permission "View logs".
- An administrator can cancel a rejected operation of somebody else, for example of a person who left. The reason stands in the audit log, and the page keeps the reason of the rejection.
- Clearer names: "Measurements in a row", "Original threshold" and "Original severity" in the alert rules, "Trusted since" for a trusted browser, "Changes in other modules" of a module, "Sign-in name" of a mail server.
- Before you install an add-on, SHISO also shows and asks about its ready-made records about people and their rights, for example "changes Role permissions (2 records)".
- The audit log no longer shows "Correlation" and "Policy revision", which were always empty.
- The automatic scans of your servers have a worker of their own. They no longer take the place of what people start, however many of them wait for a server.
- You can scan a server by hand while its automatic scan still waits to begin.
- Wrong passwords are counted for each username, whatever address of SHISO was used. The page that asks for your password again counts with the sign-in.
- After a site is removed from a web proxy, its visitors count for 30 more days when SHISO decides who may read the proxy's log. People who may not read the logs of that site's environment get the log again after those days, from then on. The Logs tab says until when. See [who sees the web proxy's log](docs/helper.md).
- The key of each server's agent is renewed once a year, by itself. The server's page shows since when the key is in use, and says so when a replaced key is used again.
- When a client leaves a server, its database and Odoo service stop closing the web proxy's log for others after 30 days, as its web sites do. For a client that left before this release, the 30 days begin with the first complete scan. People who may not read the logs of that client get the log from the end of those days on.
- The web proxy's log no longer waits for parts of a scan that say nothing about visitors: folders of add-ons, Odoo's version file, certificates and scheduled jobs. See [who sees the web proxy's log](docs/helper.md).
- In a new password the username, the word shiso and the address of your SHISO no longer count towards the length. A password of digits only is no longer refused for that alone. Passwords that exist already keep working.

### Fixed

- Alerts of a server with many slow web sites came late: the time its checks took was added to every measurement interval. The agent now measures at a fixed beat, early in the minute, so that no minute stays empty at the default interval. An agent keeps the old beat until it is updated.
- After you chose a shorter measurement interval, a server that had just been cut off could be reported as offline although it was back.
- The end of a maintenance window no longer sends an alert about a service that is already back. A service that is still down is reported with its next measurement after the window.
- The 90-day chart opens faster when single measurements are kept for a long time.

### Security

- Setting up two-step sign-in ends every other session of that person. The password alone is enough to add the first app: somebody who is asked for a code but never set one up needs Reset sign-in.
