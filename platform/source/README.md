# source

The Git repositories that hold a project's modules. SHISO only reads them.

## Django apps

This module is one app, `source`.

- `Repository` belongs to one project, which has at most one main repository. One that is read over SSH has a key pair of its own; the private half is in the vault under a reserved name and goes with the repository.
- `addresses.py` says which addresses count, and gives the one IP address to connect to. It is asked when an address is saved and again before each use.
- `services.verify(id)` asks the Git host and writes down what came out. It does not use a key that can write, and trusts no host key that nobody confirmed.
- `operations.py` makes "Verify" an operation on the project, `jobs.py` and `job_workflows.py` run it in the worker. One check of a repository at a time, at most three open ones for each project, and for all together at most half of the activities the main worker runs at a time.
- `extensions.py` gives a repository the chatter; its address, use and "Private address allowed" are in the history. A person who sees only one environment of the project does not see it.
- `git_service/` runs in a container of its own, the only place where Git runs; `git_client.py` is its caller's side. See "Git service" in `docs/development.md`.

## Depends on

- `base`: projects, the vault, the address check.
- `mail`: the chatter.
- `fleet`: operations.

## Settings

Five, in the section `code`: maximum repository size and fetch timeout (also for one project), how often SHISO looks for new commits, the maximum manifest size, and the commits shown for each branch.
