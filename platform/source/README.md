# source

The Git repositories that hold a project's modules. SHISO only reads them.

## Django apps

This module is one app, `source`.

- `Repository` belongs to one project, which has at most one main repository. One that is read over SSH has a key pair of its own; the private half is in the vault under a reserved name and goes with the repository.
- `addresses.py` says which addresses count, and gives the one IP address to connect to. It is asked when an address is saved and again before each use.
- The API takes so many new repositories from one person in a day (`source.new_repositories_per_day`).
- `services.verify(id)` asks the Git host and writes down what came out. It does not use a key that can write, and trusts no host key that nobody confirmed.
- `Branch`, `Commit` and `BranchCommit` hold what the Git host had at the last look. A branch that is gone there and a commit that a force push took away are marked; after the days of the setting the daily prune removes such a branch, unless an environment uses it. A repository keeps no more of them than it may have branches: a look removes the oldest beyond that.
- `EnvironmentBranch` is the branch an environment takes its code from: one of its own project's main repository, which the database holds too.
- The tab Code of an environment (`extensions.py`, `views/tenancy_environment_views.xml`) shows its branch, newest commit and commits; while SHISO does not reach the repository, it says so and since when. Without a main repository it only offers to add one, to whoever may. `running_commit` says "Not known" until a module that deploys fills it in, and "To deploy" counts every module of the newest commit, or says why it cannot. A branch has no page: its row opens its commits.
- `checking.py` looks for new commits: which repository is due, one look, and the prune of old commits and of branches that are gone. `schedules.py` and `job_workflows.py` run it every minute.
- `trigger_links.py` is the secret address that starts "Fetch now" with no person (`controllers/trigger_link.py`); the repository keeps only the hash of its secret, though an encrypted copy of the link can stay for up to 24 hours. One link starts at most so many fetches an hour (`MOST_AN_HOUR`).
- `reading.py` has a commit read, once: the newest one of a branch that an environment follows, and any that somebody opens. It joins the main repository with its submodules in the order in which Odoo looks for modules, and writes `CommitModule` and `CommitProblem`; the submodules and the lines of `requirements.txt` stand on the `Commit`. A submodule counts only as a repository of the same project. While one is missing, not fetched, or its commit is on no branch or tag, the commit cannot be deployed; adding, changing or fetching a repository of the project has it read again.
- `commit_problems.py` has the words of every problem and says which ones stop a deploy. What depends on an environment's Odoo version is worked out for the person who looks, and names only environments they see. The version comes from `discovery`; without it there is no such remark.
- `submodules.py` says where a submodule is and when one inside a submodule counts; its cases stand in `tests/nested_submodules.json`.
- `compare.py` is what `deploy` asks about a commit: `content_number(commit)` and `same_code(a, b)` (worker only), `compare(old, new)` (worker only), `requirements(commit)` and `addons_folders(commit)`; each raises `NoNumber` unless the commit (for `compare`: `new`) is ready. `compare` gives the modules added, removed and changed, with their versions and changed files, the Python packages that differ and whether the add-on folders do; when `old` is unknown or cannot be judged, `everything_new` says why and `added` has every module. The number is one SHA-256 over all files, submodules included (`docs/protocol/statement-v1.md`, section 4). The Git service calculates it (`git_service/number.py`).
- `shell.py` puts a repository that was not reached for one day on the Attention page.
- `operations.py` makes "Verify" and "Fetch now" operations on the project, `jobs.py` and `job_workflows.py` run it in the worker. One of the two runs for a repository at a time.
- `extensions.py` gives a repository the chatter; its address, use and "Private address allowed" are in the history. A person who sees only one environment of the project does not see it.
- `git_service/` runs in a container of its own, the only place where Git runs; `git_client.py` is its caller's side. How it is kept apart, and the limits it holds: [Git service](../../docs/development.md#git-service).

## Depends on

- `base`: projects, the vault, the address check.
- `mail`: the chatter.
- `fleet`: operations.

## Settings

In the section `code`: maximum repository size and fetch timeout (also for one project), how often SHISO looks for new commits, the maximum manifest size, the commits shown for each branch, the most branches of a repository that SHISO fetches, and the days a deleted branch stays. A look asks once a day whether the key of a repository that works can write now; a person gets one name lookup at a time from the web.

`source.fetches_per_client` is how many fetches of one client run at once: the background's looks, and apart from them the started "Verify" and "Fetch now", together with whatever else waits for a server on the main worker (`Action.holds_place`).
