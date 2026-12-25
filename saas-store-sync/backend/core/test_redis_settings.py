"""Redis on Main holds the waiting jobs next to the cache: when it is full it may only drop cache entries."""
import re
import unittest
from pathlib import Path

from django.test import SimpleTestCase

COMPOSE = Path(__file__).resolve().parents[2] / 'docker-compose.prod.yml'
MB = {'M': 1, 'G': 1024}


@unittest.skipUnless(COMPOSE.exists(), 'the compose file is not part of the backend image')
class RedisSettingsTests(SimpleTestCase):
    def setUp(self):
        self.redis = re.search(r'^  redis:\n(.*?)^  \w+:\n', COMPOSE.read_text(encoding='utf-8'), re.M | re.S).group(1)

    def test_waiting_jobs_are_never_deleted(self):
        # With and without a password. Jobs have no end time, so a volatile-* rule cannot delete them.
        self.assertEqual(re.findall(r'--maxmemory-policy (\S+)', self.redis), ['volatile-lru'] * 2)

    def test_container_has_room_above_the_redis_limit(self):
        limits = {int(n) for n in re.findall(r'--maxmemory (\d+)mb', self.redis)}
        size, unit = re.search(r'limits:.*?memory: (\d+)([MG])', self.redis, re.S).groups()
        self.assertGreaterEqual(int(size) * MB[unit], 1.5 * max(limits))
