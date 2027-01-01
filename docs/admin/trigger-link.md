# Start a check with a trigger link

For whoever manages the source of a project. SHISO looks for new commits by itself, at the interval of the setting "Look for new commits every". A trigger link makes it look at once after a push: your Git host, or a script, calls a secret address.

## Make the link

1. Open the repository and choose **New trigger link** in its gear menu.
2. Copy the link. It is shown only now; SHISO keeps no copy it could show again.

The group **Access** of the repository then says when the link was made and last used. **New trigger link** makes another one and ends the old one; **Remove trigger link** ends it. Anyone who has the link can start a check, and nothing else.

## GitHub

In the repository: **Settings**, **Webhooks**, **Add webhook**. Paste the link as **Payload URL**, leave **Secret** empty and choose **Just the push event**.

## GitLab

In the project: **Settings**, **Webhooks**, **Add new webhook**. Paste the link as **URL** and choose **Push events**.

## A script

```sh
curl -X POST 'https://shiso.example.com/api/v1/hooks/git/<your secret>'
```

## What the answer says

| Answer | Meaning |
|--------|---------|
| 202 | The link is right. SHISO starts a check, unless one already waits or runs, too many checks are open, or a person has to look at the repository first; then its own next look finds the push. |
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
