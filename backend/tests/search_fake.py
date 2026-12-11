"""A fake search provider behind the real provider interface.

Two boxes, two answers: the verifier's sandbox has outbound internet and
mine did not, so every test that reached a live search measured something
different on each.  The behaviour these tests are about - what Solus does
when a search comes back, strong or weak - is worth measuring, so it needs a
deterministic provider rather than a marker that excuses it from the run.

The fake is a provider like any other: it is registered in
solus.search._PROVIDERS and named in the config's chain, so the code under
test walks the same chain, calls the same .available()/.search() and gets
the same shape of lines.  Nothing is patched at the call site.
"""
from solus import search as S


class FakeProvider:
    """name is set per install; results are the lines it returns."""

    def __init__(self, name="fake", results=None, down=False):
        self.name = name
        self.results = list(results or [])
        self.down = down
        self.calls = []

    def available(self, cfg):
        return True

    async def search(self, query, cfg):
        self.calls.append(query)
        if self.down:
            raise S.SearchDown("fake: down")
        return list(self.results)


def install_fake_search(monkeypatch, cfg, results=None, down=False,
                        name="fake"):
    """Point this config's search chain at one deterministic provider."""
    prov = FakeProvider(name=name, results=results, down=down)
    monkeypatch.setitem(S._PROVIDERS, name, prov)
    # THE THIRD AMBIENT-STATE CARRIER (12-11): a plain attribute assignment
    # on a shared config object. monkeypatch restored the provider dict but
    # NOT this, so the chain stayed pointing at a fake for the rest of the
    # worker's life and later tests in the same worker inherited a search
    # they never asked for. ContextVars and os.environ were the first two.
    monkeypatch.setattr(cfg, "web_search_chain", [name], raising=False)
    return prov
