# What a walled command may read, and why

The landlock wall (`stick/landlock.py`) is an allowlist: where it is armed, a
command sees the paths named in `allow_list()` and nothing else. That makes
every line below a decision, and the list is written here so the next person
changes it in one place with a reason rather than adding a path each time a
tool breaks.

## Where this wall is armed, and where it is not

**Only on a box where bubblewrap cannot prove itself.** On a box where bwrap
passes - his box - bwrap is the confinement and this wall is not armed at all.
The namespace there does not contain the store, the secrets store or
`/etc/stick`: they are absent, not denied, every child inherits that, and
nothing inside has a capability. The shapes a name-based floor misses are
caught there by the namespace. So the list below describes the fallback box,
not his.

The one thing bwrap does not protect on a box where it passes is a workspace
or working folder that covers the data dir, because that folder is bound
read-write. `allow_list()` refuses such a folder with `UnsafeWorkspace`, and
bwrap cannot refuse it, so `shellrun.bwrap_argv()` calls the same predicate
(`landlock.covers_store()`) before it builds the argv and refuses the command.
Measured 12-17 with bwrap passing and the wall not armed:
`STICK_WORKSPACE_ROOT` at the data dir made `cat stick.db` return the store
through the shell tool.

The rule that decides it: **allow the config files a tool needs to RUN; never
the ones whose purpose is a credential.** A command inside the wall has no
network (the network rule refuses the verbs, and the ruleset handles no
network access), so a tool that insists on a credential store could not have
finished its work anyway - and the store itself is exactly what must not be
readable.

## The tools he actually runs, and what each reads

| Tool | Reads | Where | In the wall? | Why |
|---|---|---|---|---|
| git | system config | `/etc/gitconfig` | **read-only** | git treats an unreadable one as **fatal**: `git init` returns 128 with "unknown error occurred while reading the configuration files", while `git --version` stays green |
| git | his identity and settings | `~/.gitconfig` | **read-only** | the name and email a commit is signed with; not a secret |
| git | the XDG place | `~/.config/git/config` | **read-only** | git reads it before `~/.gitconfig` |
| git | credential store | `~/.git-credentials` | **no** | a credential for the network |
| ssh | client config | `/etc/ssh/ssh_config`, `/etc/ssh/ssh_config.d` | **read-only** | how the client behaves at all |
| ssh | known hosts | `/etc/ssh/ssh_known_hosts`, `~/.ssh/known_hosts` | **read-only** | which hosts are trusted; without it every connection is a prompt |
| ssh | his own config | `~/.ssh/config` | **read-only** | host aliases and ports; the keys in that folder stay denied |
| ssh | private keys | `~/.ssh/id_*` | **no** | the keys themselves; the deny rule refuses them by name as well |
| python | stdlib and site-packages | `/usr`, the venv | **read-only + exec** | the interpreter and its packages |
| python | user site | `site.getusersitepackages()` | **read-only** | a command may import a package installed for the user |
| python | user base bin | `~/.local/bin` | **no** | executables come from `PATH`, which is `/usr/bin` |
| node/npm | modules | `/usr/lib/node_modules` | **read-only + exec** | under `/usr`, already allowed |
| npm | config | `~/.npmrc`, `/etc/npmrc` | **no** | may hold a registry token; an install needs the network anyway |
| npm | cache | `~/.npm` | **no** | only useful for a networked install |
| pip | config | `/etc/pip.conf`, `~/.config/pip/pip.conf` | **no** | may hold an index credential; installing needs the network |
| pip | cache | `~/.cache/pip` | **no** | same |
| cargo | config and registry | `~/.cargo/config.toml`, `~/.cargo/registry` | **no (today)** | not installed on his box; if cargo ever runs there, `~/.cargo/registry` read-only is the line to add |
| curl/wget | TLS roots | `/etc/ssl/certs` | **read-only** | verifying a server, when a command has been given the network |
| curl/wget | rc files | `~/.curlrc`, `~/.wgetrc` | **no** | may hold credentials or proxies |
| gh, docker | token stores | `~/.config/gh/hosts.yml`, `~/.docker/config.json` | **no** | credentials |
| a login shell | rc files | `/etc/profile`, `~/.bashrc`, `~/.profile` | **no** | the product runs `sh -c`, not a login shell; a login shell's rc files are arbitrary code from his home, and refusing them costs a warning rather than a failure |

## The folders, and the four that are refused on purpose

| Path | Access | Why |
|---|---|---|
| the command's own folder | read-write | the only place it may write |
| `/usr`, `/bin`, `/sbin`, `/lib`, `/lib64` | read-only + exec | binaries, the loader and the shared libraries |
| `/etc/ld.so.cache`, `/etc/ld.so.conf`, `/etc/nsswitch.conf`, `/etc/passwd`, `/etc/group`, `/etc/hosts`, `/etc/resolv.conf`, `/etc/localtime`, `/etc/ssl/certs`, `/etc/alternatives` | read-only, file by file | without the loader cache nothing starts; the rest are names, DNS, the clock, TLS roots and which interpreter a name points at |
| `/dev/null` | read-write | the stream every command discards into |
| `/dev/zero`, `/dev/urandom`, `/dev/random` | read-only | zeroes and randomness |
| `/proc` | read-only | every interpreter reads it. **This leaves `/proc/<pid>/environ` readable to the same uid**, which is why the unconfined floor keeps its own arm for that spelling even with the wall up |
| `/etc` as a folder | **refused** | his provider keys and bot token are in `/etc/stick/stick.env` |
| `$HOME` as a folder | **refused** | for the same shape of reason |
| `/tmp` | **refused** | `TMPDIR` points into the scratch instead |
| the data dir | **refused** | the store and the secrets store live in it |

## The folder itself is checked by the module, not by the caller

`allow_list()` raises `UnsafeWorkspace` when the writable folder is the data
dir or an ancestor of it. Without that, the safety of the wall rests on
`tools.py` happening to pass the scratch: gate 6 showed that with the folder
set to the data dir, `cat stick.db` returned the file. A caller that passes the
wrong folder now gets a refusal that says so instead of a wall that pretends.

That predicate is shared with the bwrap path (`landlock.covers_store()`), so
the two confinements cannot drift: a folder refused a wall is a folder bwrap
will not bind either.

## What was accepted on his box (12-17)

The shape the wall must not break: `sandbox_state` reads passed with `no_proc`
and bwrap, `workspace_root` is `/var/lib/stick-work`, and through
`shellrun.run` as solus a bare `echo ok`, a write to `/tmp`, and a mkdir plus a
write in the working folder all return rc 0, with `/proc` absent inside the
namespace by design. A wall that makes any of those three fail is an outage,
not a wall.

Measured on that box, where the wall is not armed, so what refuses the store
is the namespace: `ls /etc` shows only the bound files and no `solus`
directory, and the store's path answers "No such file or directory" by
literal path and `FileNotFoundError` built from character codes.

Measured with the wall up, on a box that needs it: `git init`, `git commit`,
`git status` and `git log` all rc 0 (they were 128 before the config lines),
`python3 -c` rc 0, and the store and `/etc/stick/stick.env` denied by literal
path and by a path built from character codes.

# The network half (ABI 4)

The same ruleset can handle `CONNECT_TCP`. With that access handled and **no
rule allowing a port**, the kernel refuses every TCP connect with EACCES - so a
command that reaches out is stopped whether or not it looks like a network
command. That is the case the name-based network rule cannot see: `python3 -c`
opening a socket, or a host assembled at run time from character codes.

`BIND_TCP` is deliberately **not** handled: a listening socket is not a route
out, and handling it would break every local server a command starts.

## What it does not cover, measured not claimed

| Case | Result inside the wall | Why |
|---|---|---|
| TCP connect, literal host | denied (EACCES) | CONNECT_TCP handled, no port allowed |
| TCP connect, host built from character codes | denied (EACCES) | the wall is on the socket call, not on the text |
| TCP connect to `127.0.0.1` | denied (EACCES) | no port is allowed, local or not |
| UDP `sendto` | **SENT** | landlock has no UDP rule at ABI 4 |
| local `bind` + `listen` | **BOUND** | bind is not handled |

`python3 -m stick.landlock --net-proof host:port ...` prints exactly that table
for the box it runs on, and exits non-zero unless every TCP target is denied.

## Who is NOT behind this wall

The wall applies to a **tool command** - the shell tool, execute_code, and a
detached `start_command` job - and nothing else. The product's own network work
runs outside it, on purpose:

- `stick/update.py` runs `git fetch` and the installer with `subprocess.run`
  directly, not through `shellrun.run`, so a self-update is unaffected.
- `deploy/install.sh` runs as root from systemd, before or outside the app.
- a `pip install` during an upgrade is run by the installer, not by a tool.

The one thing to keep in mind: a tool command that is **approved** for the
network is run with the wall's network handling switched off for that one
command (`landlock_deny_network=False`), because an approval that the wall then
denies would be a no-op. The approval is the same one the network rule asks
for; the wall is what catches what that rule cannot see.
