"""Run inside the app container after Compose has checked liveness."""
from http.client import HTTPConnection, HTTPException
import json
import time


def wait_ready(timeout=60):
    deadline = time.monotonic() + timeout
    last = 'no response'
    while (remaining := deadline - time.monotonic()) > 0:
        conn = HTTPConnection('127.0.0.1', 8000, timeout=min(3, remaining))
        try:
            conn.request('GET', '/api/ready')
            response = conn.getresponse()
            last = f'HTTP {response.status}'
            if response.status == 200:
                if json.loads(response.read(256)) != {'ok': True}:
                    raise SystemExit('Unexpected readiness response')
                print('Space is ready. Database read succeeded.')
                return
            if response.status != 503:
                raise SystemExit(f'Unexpected readiness status: {last}')
        except (OSError, HTTPException) as exc:
            last = type(exc).__name__
        except ValueError:
            raise SystemExit('Invalid readiness response') from None
        finally:
            conn.close()
        time.sleep(max(0, min(2, deadline - time.monotonic())))
    raise SystemExit(f'Space was not ready within {timeout}s ({last}). Check app and database logs.')


if __name__ == '__main__':
    wait_ready()
