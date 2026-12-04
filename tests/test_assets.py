"""The hub serves an explicit list of files, so a new dashboard module must be on it."""
import unittest

from support import ROOT

import serve


class AssetListTests(unittest.TestCase):
    def test_every_dashboard_module_is_served(self):
        modules = {path.stem for path in (ROOT / "assets/js").glob("*.js")}
        self.assertEqual(modules, set(serve.JS_MODULES), "add new assets/js modules to serve.JS_MODULES, or remove stale names")


if __name__ == "__main__":
    unittest.main()
