# What an uninstall removes

```sh
sudo bash deploy/install.sh --uninstall           # keeps his data
sudo bash deploy/install.sh --uninstall --purge   # removes it too
```

**Read this before running it on a box that was installed before the
manifest.** That install did not write one, so the first uninstall cannot know
about the shell user, its folder, the swapfile or the rotation rule it made,
and it will leave them behind while removing the code and the unit. Run the
installer once more first (it upgrades in place and writes the manifest), then
the uninstall removes all of it.

## It removes what it made, not a list it hopes is complete

The install writes `/etc/solus/install-manifest.txt` as it goes: one entry per
thing it created, added at the moment it is created. The uninstall reads that
file and removes exactly those entries, then prints each one. A path that is
not in the manifest is not touched, because it is not the install's to remove.

The first line is a marker, not an entry: `# complete` when the install
reached its last step, `# incomplete` when it stopped part way. A stopped
install's manifest names only what it got to, so the uninstall removes that
and says the rest is not in it, instead of reading like a finished install
that found nothing more to remove.

Entries are a path, or one of these:

| entry | what it removes |
| --- | --- |
| `/opt/solus`, a path | that file or folder |
| `logrotate:/etc/logrotate.d/solus` | the rotation rule |
| `user:solus-shell` | the shell user, if it is still there |
| `group:solus-shell` | its group |
| `fstab:/swapfile` | the fstab line the install added for the swapfile |

Real run, into a test root:

```
== Solus uninstall
  removed: /root/opt/solus /root/etc/logrotate.d/solus
           /root/etc/systemd/system/solus.service /root/usr/local/bin/solus-ctl
  kept: /root/var/lib/solus /root/etc/solus (his data and config; --purge removes them too)
  nothing else was touched: everything above is a path this install made
```

## What it keeps

- His data and his config, unless `--purge` is asked for by name. That is the
  only path that deletes the agent's memory, and it has to be named.
- The manifest itself, in the config folder, so a later install and uninstall
  still know what is theirs.
- Anything else on the box. A file he put next to the config stays, and a test
  plants one to prove it.
- The empty parent folders (`/opt`, `/usr/local/bin`) if they are empty. On a
  real host they already exist; in a test root they are left rather than
  guessed at.

## Before the manifest

An install from an older build has no manifest. The uninstall then says so and
removes the paths the doc has always named (the unit, `solus-ctl`, the
rotation rule, the code) rather than pretending to a completeness it cannot
know. The shell user, its folder and the swapfile line from that generation are
left: they were not recorded, and guessing at them is how a script removes
something that was not its.
