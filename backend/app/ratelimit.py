"""A fixed-window import budget shared by every API process.

INCR and EXPIRE run in one Lua script, so the counter and its expiry cannot drift
apart (a crash between the two would otherwise leave a key that never expires).
"""

from __future__ import annotations

from dataclasses import dataclass

from redis import Redis

_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
local ttl = redis.call('TTL', KEYS[1])
return {count, ttl}
"""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: int
    retry_after: int


class ImportBudget:
    def __init__(self, redis: Redis, limit: int, window_seconds: int, key: str = "ri:import-budget") -> None:
        self.limit, self.window, self.key = limit, window_seconds, key
        self._script = redis.register_script(_SCRIPT)

    def take(self, scope: str) -> Decision:
        count, ttl = self._script(keys=[f"{self.key}:{scope}"], args=[self.window])
        allowed = count <= self.limit
        return Decision(allowed, max(0, self.limit - count), 0 if allowed else max(1, int(ttl)))
