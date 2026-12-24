"""The Git service: the one part of SHISO that runs Git.

Git has had flaws that let a repository run code. So Git runs here, in a container of its own that
holds none of SHISO's keys, no database password and no volume but the copies of the repositories,
and that only its caller can reach. The caller names everything a call needs: the address, the IP
it checked, the host's identity, one repository key and the limits. The service keeps none of it.

Three kinds of processes: `starter`, the first one, which may switch the user and has no other
right; the HTTP side in `__main__`; and `one_call`, which runs Git under the user id of its
repository. The key of a call goes to the ssh-agent of that call only. What a flaw in Git could
still do is in docs/development.md, "Git service".

Plain Python: nothing here imports Django, a package or another part of SHISO.
"""
