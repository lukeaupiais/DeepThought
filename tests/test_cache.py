"""The engine's cache directory."""

from pathlib import Path
import unittest

from deepthought.common.cache import cache_directory


class CacheDirectoryTest(unittest.TestCase):
    def test_configured_cache_comes_first(self):
        environ = {"DEEPTHOUGHT_CACHE": "/tmp/dt", "XDG_CACHE_HOME": "/tmp/xdg"}
        self.assertEqual(cache_directory(environ), Path("/tmp/dt"))

    def test_xdg_cache_home_holds_a_deepthought_folder(self):
        environ = {"XDG_CACHE_HOME": "/tmp/xdg"}
        self.assertEqual(cache_directory(environ), Path("/tmp/xdg/deepthought"))

    def test_home_cache_is_the_fallback(self):
        self.assertEqual(cache_directory({}), Path.home() / ".cache" / "deepthought")


if __name__ == "__main__":
    unittest.main()
