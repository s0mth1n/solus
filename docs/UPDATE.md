# Updating a box from chat

An upgrade is the same install command again. That is fine when he is at the
box and useless when the box is a VPS and he is not, so `/update` exists.

```
/update          what is installed, and what an update would run
/update now      the same thing, behind an approval card, then it runs
```

## What it says

```
Installed: 8518334 on solus/self-update in /opt/solus.
An update runs exactly this:
bash /opt/solus/deploy/install.sh --upgrade
Say `/update now` and I will show it for approval first. It fetches the branch,
runs the migration on a copy before touching anything, records what it
replaced, and restarts. Your data and config are not touched.
```

And when it cannot:

```
I cannot update this box yet: no GitHub token on the box (SOLUS_GIT_TOKEN is
not set and there is no /etc/solus/git-token), so the fetch would wait for a
password.
```

A box that was not installed by the installer says that instead of pretending:
not a git checkout, or no `deploy/install.sh`, is a plain "this box cannot
update itself" with the reason.

## The card

`/update now` raises an approval card that quotes the exact command, not a
summary of it, and nothing runs until he says yes. Deny and nothing is
changed. Approve and the installer's own upgrade runs in the background: it
fetches, runs the migration preflight on a copy of his data, records what it
replaces (so `--rollback` works), migrates, and restarts. The reply says when
it finished, and on a failure says nothing was replaced and shows the tail.

An update replaces the code that is answering him, which is why it is behind a
card and not a background job.

## Where the token comes from

The clone's remote is plain https, so a fetch with no credential waits for a
password that nobody is there to type. The installer therefore keeps the token
it was given in `/etc/solus/git-token` (0600, owned by the service user) and
sets `SOLUS_GIT_TOKEN_FILE` to it in the env file. Shell commands run as
`solus-shell`, a different user, so that file is not in their reach
(docs/SHELL-IDENTITY.md).

Without a token nothing is guessed at and nothing half-runs: `/update` says the
box cannot update itself and why, and `/update now` does not even raise a card.

## What it does not do

- It does not pull anything itself. A second implementation of fetch, preflight,
  migrate and restart would be a second way to lose his data.
- It does not roll back. If an update goes wrong, `bash deploy/install.sh
  --rollback` is the documented path (docs/DEPLOY-VPS.md section 5).
- It does not update a box that was installed some other way: no installer, no
  update.
