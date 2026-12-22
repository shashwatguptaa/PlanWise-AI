"""Aggregate daily counters. Never store chat text in telemetry."""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from redis.exceptions import RedisError

from src.adaptive.workers import redis
from src.utils.settings import settings

current = ContextVar("usage", default=None)


def count(**values):
    stats = current.get()
    if stats is not None:
        stats.update(values)


def daily():
    return f"planwise:usage:{datetime.now(UTC):%Y-%m-%d}"


@contextmanager
def track():
    stats = Counter(requests=1)
    token = current.set(stats)
    try:
        yield stats
    except Exception:
        stats["errors"] += 1
        raise
    finally:
        current.reset(token)
        if not stats["calls"] and not stats["errors"] and not stats["hits"]:
            stats["local"] += 1
        if settings.APP_ENV == "production":
            try:
                key = daily()
                with redis().pipeline() as pipe:
                    for name, value in stats.items():
                        pipe.hincrby(key, name, value)
                    pipe.expire(key, 31 * 86400).execute()
            except RedisError:
                pass


def report():
    try:
        data = Counter(
            {k.decode(): int(v) for k, v in redis().hgetall(daily()).items()}
        )
    except RedisError:
        return "Usage counters are temporarily unavailable."
    # GPT-OSS 20B public USD list prices per million tokens. Voice excluded.
    cost = (
        (data["inputs"] - data["cached"]) * 0.17
        + data["cached"] * 0.09
        + data["outputs"] * 0.36
    ) / 1_000_000
    return (
        f"PlanWise · {datetime.now(UTC):%d %b} UTC · all accounts\n"
        f"Assistant requests · {data['requests']}\nLocal only · {data['local']}\n"
        f"Groq attempts · {data['calls']} (voice {data['voice']})\n"
        f"Calls avoided by cache · {data['hits']}\nOffline fallbacks · {data['fallbacks']}\n"
        f"Rate limits · {data['limited']}\nRequest errors · {data['errors']}\n\n"
        f"Input tokens · {data['inputs']} (cached {data['cached']})\n"
        f"Output tokens · {data['outputs']}\n"
        f"Estimated text cost · US${cost:.6f}\n"
        "List rates for reported tokens only. Excludes voice and free allowances."
    )
