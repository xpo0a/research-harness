from unittest import TestCase
from scopes import hold


class ScopeTests(TestCase):
    def test_new_topics_blocked(self):
        self.assertTrue(hold({"body": {"topic": "unregistered"}}))
        self.assertFalse(hold({"body": {"topic": "replication"}}))
