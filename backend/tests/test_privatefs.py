"""The privatefs contract itself.

Kept apart from the mode tests on purpose: this file imports a module that
does not exist on base, so an ImportError here is the honest and expected
result. The behaviour tests - the four paths that were landing 0644 - live in
test_file_modes.py and import nothing new, so they run on pristine main and
fail there for a behavioural reason rather than an import.
"""
import os
import stat

from solus import privatefs


def mode_of(path):
    return stat.S_IMODE(os.stat(str(path)).st_mode)


def test_private_open_creates_a_private_file_even_with_a_loose_umask(tmp_path):
    """The explicit way in, for a write site that cannot rely on the umask."""
    old = os.umask(0o022)
    try:
        path = os.path.join(str(tmp_path), "scratch.txt")
        with privatefs.private_open(path, "w") as f:
            f.write("x")
        got = mode_of(path)
    finally:
        os.umask(old)
    assert got == 0o600, oct(got)


def test_private_dir_makes_the_folder_private_even_if_it_existed(tmp_path):
    folder = tmp_path / "made"
    os.makedirs(folder)
    os.chmod(folder, 0o755)
    privatefs.private_dir(str(folder))
    assert mode_of(folder) == 0o700, oct(mode_of(folder))
