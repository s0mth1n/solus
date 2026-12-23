"""The old name of the stick package, kept so old commands and imports work.

`python -m solus` and `import solus.agent` both reach the same module objects
as `stick`: solus.X is stick.X, not a second copy. Remove after one release.
"""
import importlib
import importlib.abc
import importlib.util
import sys

import stick as _stick


class _OldName(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith("solus.") and fullname != "solus.__main__":
            return importlib.util.spec_from_loader(fullname, self)
        return None

    def create_module(self, spec):
        return importlib.import_module("stick." + spec.name[len("solus."):])

    def exec_module(self, module):
        sys.modules[module.__spec__.name] = module

    def get_code(self, fullname):
        # `python -m solus.X` asks the loader for code to run as __main__
        name = "stick." + fullname[len("solus."):]
        return importlib.util.find_spec(name).loader.get_code(name)


if not any(isinstance(f, _OldName) for f in sys.meta_path):
    sys.meta_path.insert(0, _OldName())

__path__ = [__import__("os").path.dirname(__file__)]
__version__ = getattr(_stick, "__version__", "")
