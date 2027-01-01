# Start a fetch with a trigger link

For whoever manages the source of a project. SHISO checks for new commits by itself, at the interval of the setting "Check interval (minutes)" (Settings, Code). A trigger link makes it fetch at once after a push: your Git host, or a script, calls a secret address. The Git host must be able to reach this SHISO address.

## Make the link

1. Open the repository and choose **New trigger link** in its gear menu.
2. Copy the link. It is shown only now. SHISO may keep an encrypted copy for up to 24 hours, as it does for invitations and API tokens.

The group **Access** of the repository then says when the link was made and last used. **New trigger link** makes another one and ends the old one; **Remove trigger link** ends it. Anyone who has the link can start a fetch, and nothing else. One link starts at most 12 fetches an hour; a later push is found at SHISO's next check.

If you restore SHISO from a backup, a link you removed since that backup works again. Remove it again.

## GitHub

In the repository: "Settings", "Webhooks", "Add webhook". Paste the link as "Payload URL", leave "Secret" empty and choose "Just the push event".

## GitLab

In the project: "Settings", "Webhooks", "Add new webhook". Paste the link as "URL" and choose "Push events".

## A script

```sh
curl -X POST 'https://shiso.example.com/api/v1/hooks/git/<your secret>'
```

## What the answer says

| Answer | Meaning |
|--------|---------|
| 202 | The link is right. SHISO fetches now, or, when a fetch or a verification already waits or runs, too many are open or the link has had its 12 this hour, finds the push at its next check. While the repository waits for a person (not verified yet, for example), nothing is fetched. |
| 404 | No such link: removed, replaced or mistyped, or the client is not active. |
| 429 | Too many calls from one address (300 in a minute). |

Only `POST` counts. SHISO does not read what the call sends.

## Keep the link out of your proxy's log

The secret stands in the address, so the access log of a proxy in front of SHISO would hold it. SHISO writes none of its own. With nginx:

```nginx
location /api/v1/hooks/ {
    access_log off;
    error_log /dev/null crit;
    proxy_pass http://127.0.0.1:8000;
    # and the same proxy_set_header lines as for the rest of SHISO
}
```

The second line is there because nginx's error log writes the address when SHISO does not answer. Take the port from your own setup. If the link did reach a log, make a new one.
