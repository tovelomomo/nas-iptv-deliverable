import os
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent


class DeliveryTests(unittest.TestCase):
    def test_seed_pool_is_present(self):
        self.assertTrue((ROOT / "seed/sources.json").exists())
        self.assertTrue((ROOT / "seed/catalog.json").exists())
        self.assertTrue((ROOT / "seed/plugin-review.json").exists())
        self.assertTrue((ROOT / "seed/plugin-assets").is_dir())

    def test_ai_search_disabled_without_config(self):
        from iptv.store import init
        from iptv.worker import discover
        init()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AI_ENABLED", None)
            os.environ.pop("DEEPSEEK_API_KEY", None)
            result = discover("")
        self.assertIn("DEEPSEEK_API_KEY", result["状态"])

    def test_default_subscriptions_use_local_base(self):
        from iptv.web import app
        with patch.dict(os.environ, {"LOCAL_BASE_URL": "http://192.168.9.8:18881",
                                     "IPTV_ROLE": "public"}, clear=False):
            os.environ.pop("PUBLIC_BASE_URL", None)
            body = app.test_client().get("/yingshicang.json").get_json()
        self.assertEqual([item["url"] for item in body.get("urls", [])],
                         ["http://192.168.9.8:18881/yingshicang-vod.json?base=local"])

    def test_public_base_url_adds_online_and_local_sources(self):
        from iptv.web import app
        with patch.dict(os.environ, {"LOCAL_BASE_URL": "http://192.168.9.8:18881",
                                     "PUBLIC_BASE_URL": "https://tv.example.com",
                                     "IPTV_ROLE": "public"}):
            body = app.test_client().get("/yingshicang.json").get_json()
        urls = [item["url"] for item in body.get("urls", [])]
        self.assertIn("http://192.168.9.8:18881/yingshicang-vod.json?base=local", urls)
        self.assertIn("https://tv.example.com/yingshicang-vod.json?base=online", urls)

    def test_public_base_url_is_used_for_subscriptions(self):
        from iptv.web import app
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": "https://tv.example.com", "IPTV_ROLE": "public"}):
            body = app.test_client().get("/yingshicang.json").get_json()
        self.assertTrue(any(item["url"].startswith("https://tv.example.com/")
                            for item in body.get("urls", [])))


if __name__ == "__main__":
    unittest.main()
