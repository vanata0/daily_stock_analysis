# -*- coding: utf-8 -*-
"""Keys the provider itself rejects (invalid / out of quota) sit out a cooldown.

Before: once every key had 3 errors the counts were reset, so an exhausted key
was retried on every search forever, adding a failed request to each lookup.
"""

import sys
import time
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

if "newspaper" not in sys.modules:
    sys.modules["newspaper"] = MagicMock()

from src.search_service import BochaSearchProvider, TavilySearchProvider


def _http(status: int, message: str = "quota exceeded") -> SimpleNamespace:
    return SimpleNamespace(
        status_code=status,
        headers={"content-type": "application/json"},
        text=f'{{"message": "{message}"}}',
        json=lambda: {"message": message},
    )


class TestRejectedKeyCooldown(unittest.TestCase):
    def test_rejected_key_is_not_retried_until_cooldown_expires(self) -> None:
        provider = BochaSearchProvider(["key-a"])
        with patch("src.search_service._post_with_retry", return_value=_http(403)) as post:
            first = provider.search("q", max_results=3, days=3)
            second = provider.search("q", max_results=3, days=3)

        self.assertTrue(first.key_rejected)
        self.assertEqual(post.call_count, 1, "a rejected key must not be sent again")
        self.assertFalse(second.success)
        self.assertFalse(provider.is_available, "service loops should skip the provider")

        provider._key_suspended_until["key-a"] = time.time() - 1
        self.assertTrue(provider.is_available, "the key comes back after the cooldown")

    def test_only_the_rejected_key_is_skipped(self) -> None:
        provider = BochaSearchProvider(["bad-key", "good-key"])
        with patch("src.search_service._post_with_retry", return_value=_http(401, "invalid key")):
            provider.search("q", max_results=3, days=3)
        self.assertTrue(provider.is_available)
        self.assertEqual({provider._get_next_key() for _ in range(4)}, {"good-key"})

    def test_transient_errors_do_not_suspend_the_key(self) -> None:
        provider = BochaSearchProvider(["key-a"])
        with patch("src.search_service._post_with_retry", return_value=_http(500, "upstream down")):
            for _ in range(5):
                resp = provider.search("q", max_results=3, days=3)
        self.assertFalse(resp.key_rejected)
        self.assertTrue(provider.is_available)
        self.assertEqual(provider._get_next_key(), "key-a")

    def test_tavily_usage_limit_suspends_the_key(self) -> None:
        class UsageLimitExceededError(Exception):
            pass

        class _Client:
            def __init__(self, api_key=None, **_kwargs):
                pass

            def search(self, **_kwargs):
                raise UsageLimitExceededError("This request exceeds your plan's set usage limit.")

        module = ModuleType("tavily")
        module.TavilyClient = _Client
        provider = TavilySearchProvider(["tavily-key"])
        with patch.dict(sys.modules, {"tavily": module}):
            resp = provider.search("q", max_results=3, days=3)

        self.assertTrue(resp.key_rejected)
        self.assertFalse(provider.is_available)


if __name__ == "__main__":
    unittest.main()
