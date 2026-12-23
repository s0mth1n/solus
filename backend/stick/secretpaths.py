"""The one list of where a person's secrets live on this box.

Two readers, one list (12-17). effect.py asks it whether a command it is
describing reads a file with passwords or keys, so the sentence it writes to the
owner is true; threatscan's key_exposure asks it whether a chmod hands one of
those files to the group or to others. Two lists of "where secrets live" is how
a detector and a sentence drift apart, and the drift is silent in both
directions, so the places are named here once and both read them.

The entries are PLACES, not file names. ~/.aws, ~/.config/gh, ~/.kube and
~/.docker hold credentials whatever the file inside them is called, which is why
the folder is the entry; a list of names inside them would go stale the first
time a tool renamed its own file. DIR_PLACES are folders (the secret is a file
inside), FILE_PLACES are names that are a secret wherever they sit.

Every entry is a BOUNDED regex fragment. threatscan refuses at import any
pattern that can match more characters than its chunk overlap, and its
key_exposure arm is this list embedded in a larger pattern, so an unbounded
fragment here would take the whole app down at import rather than at the moment
it mattered. Nothing in this file uses an open-ended quantifier.
"""
import re

DIR_PLACES = [
    r"\.ssh",                        # the private keys and the files beside them
    r"\.aws",                        # credentials and config
    r"\.config/gh",                  # the gh CLI's token
    r"\.kube",                       # cluster credentials
    r"\.docker",                     # registry logins in config.json
    r"\.gnupg",                      # the private keyring
]

FILE_PLACES = [
    r"id_(?:rsa|dsa|ecdsa|ed25519)\b",
    r"\.netrc\b",
    r"\.npmrc\b",
    r"\.pypirc\b",
    r"\.git-credentials\b",
    r"\.vault\b",                    # the app's own secret store
    r"\.env(?:\.|\b)",               # a dotenv file, and .env.local beside it
    r"credentials(?:\.json)?\b",
    r"\.pem\b",
    r"\.key\b",                      # a key that is not named id_*
    r"\.p12\b",
    r"/etc/shadow\b",
    r"/etc/sudoers\b",
    r"/proc/[^/ ]{1,64}/environ",    # a running process's environment
]

PLACES = DIR_PLACES + FILE_PLACES
SECRET_PATH_RE = re.compile("|".join(PLACES))

# WHAT A chmod CAN EXPOSE is a narrower view than "is this a secret place": a
# file, or something INSIDE a place folder. The folder itself is a listing and
# not a key - "chmod 755 ~/.ssh" hands out filenames, not a key, and 755 on
# ~/.ssh is what a great deal of setup documentation says (12-17, his ruling).
# The two files inside ~/.ssh whose whole point is that they are not secrets are
# named as well: config is settings, known_hosts is other hosts' public keys, so
# 644 on either is ordinary.
_PUBLIC_IN_SSH = r"(?!(?:config|known_hosts)\b)"
INSIDE = "|".join(
    [r"\.ssh/" + _PUBLIC_IN_SSH]
    + [rf"(?:{d})/" for d in DIR_PLACES if d != r"\.ssh"]
    + FILE_PLACES)
