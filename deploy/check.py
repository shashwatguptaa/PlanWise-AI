"""Check a local deployment without creating an account or contacting integrations."""

import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener


def check():
    root = "http://127.0.0.1:" + str(int(os.getenv("PLANWISE_PORT", "8012")))
    opener = build_opener(ProxyHandler({}))
    for _ in range(60):
        try:
            with opener.open(root + "/ready", timeout=4) as response:
                if response.status == 200:
                    break
        except (URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(2)
    else:
        raise SystemExit(
            "No heartbeat. Check migrate, redis, worker, beat and api logs."
        )
    for path, status in [
        ("/live", 200),
        ("/health", 200),
        ("/docs", 404),
        ("/openapi.json", 404),
        ("/analytics/export", 401),
    ]:
        try:
            with opener.open(root + path, timeout=5) as response:
                actual = response.status
        except HTTPError as error:
            actual = error.code
        if actual != status:
            raise SystemExit(f"{path} returned {actual}, expected {status}")
    print(
        "Ready. Database, queue heartbeat, private API and production docs settings verified."
    )


if __name__ == "__main__":
    check()
