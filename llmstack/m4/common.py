"""Small standard-library primitives used by the M4 mode."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request


class LocalError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class CompletedRejection(LocalError):
    """The native server finished the request and itself declared its output unusable.

    The state is known: generation ended, no tool call was delivered or executed, and the server reports the failure in a
    well-formed error object. It is therefore not an uncertain inference: the native budget is settled (the reserved output is
    charged), the session stays usable, and the gateway may submit the same request exactly once more.
    """


class HeadroomCompressionError(LocalError):
    """The proxy reported failed compression after possible forwarding."""


def now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def stamp() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def write_json(path: Path, data, *, exclusive: bool = False):
    """Atomic snapshots so dashboard readers never consume half a JSON file."""
    import tempfile
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise LocalError('Refusing symlinked output: ' + str(path))
    if exclusive:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2); f.write('\n')
        return
    fd, temporary = tempfile.mkstemp(prefix='.'+path.name+'-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2); f.write('\n')
            f.flush(); os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def append_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(data, ensure_ascii=False) + '\n')
    path.chmod(0o600)


def loopback_url(url: str):
    u = urllib.parse.urlsplit(url)
    if u.scheme != 'http' or u.hostname not in {'127.0.0.1', '::1', 'localhost'} or u.username or u.password:
        raise LocalError('Only explicit loopback HTTP endpoints are permitted.')
    if u.query or u.fragment:
        raise LocalError('Endpoint URL cannot contain a query or fragment.')
    return u


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise LocalError('Local API redirects are refused.', 502)


def _check_headroom_compression(headers):
    if headers is not None and headers.get('x-headroom-compression-failed', '').strip().lower() == 'true':
        raise HeadroomCompressionError('Headroom reported compression failure; the request may already have been forwarded. '
                                       'Stop and inspect Headroom before restarting. Do not retry automatically.', 502)


def request_json(url: str, payload=None, *, token: str | None = None, timeout: float = 300, session_id: str | None = None, headroom_proxy_token: str | None = None, reject_headroom_compression_failure: bool = False):
    loopback_url(url)
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if session_id:
        headers['X-Kowalski-Session'] = session_id
    if headroom_proxy_token:
        headers['X-Headroom-Proxy-Token'] = headroom_proxy_token
    req = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(), headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as r:
            if reject_headroom_compression_failure:
                _check_headroom_compression(r.headers)
            data = r.read(16 * 1024 * 1024 + 1)
            if len(data) > 16 * 1024 * 1024:
                raise LocalError('Local response exceeded 16 MiB.', 502)
            return json.loads(data)
    except urllib.error.HTTPError as e:
        if reject_headroom_compression_failure:
            _check_headroom_compression(e.headers)
        message = e.read(8192).decode('utf-8', errors='replace')
        raise LocalError(f'Local HTTP {e.code}: {message}', e.code) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise LocalError(f'Local transport failure: {e}. Timeout is not cancellation.', 502) from e
    except (json.JSONDecodeError, UnicodeError) as e:
        raise LocalError('Local API did not return valid JSON.', 502) from e


def offline_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.lower() in {'http_proxy', 'https_proxy', 'all_proxy'}:
            env.pop(key)
    env.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
               TOKENIZERS_PARALLELISM='false', NO_PROXY='127.0.0.1,localhost,::1')
    return env


def run_process(cmd: list[str], *, cwd: Path, env: dict[str, str], timeout: float,
                stdout_path: Path, stderr_path: Path, check=None) -> dict:
    """Terminate only the process group created by this call; never pkill a name."""
    start = time.monotonic()
    with stdout_path.open('w') as out, stderr_path.open('w') as err:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out, stderr=err, start_new_session=True)
        timed_out = False
        try:
            if check is None:
                code = p.wait(timeout=timeout)
            else:
                deadline = time.monotonic() + timeout
                while p.poll() is None:
                    check()  # ownership/resource health, not a second model request
                    remaining = deadline - time.monotonic()
                    if remaining <= 0: raise subprocess.TimeoutExpired(cmd, timeout)
                    try: p.wait(timeout=min(.25, remaining))
                    except subprocess.TimeoutExpired: pass
                check()
                code = p.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            stop_owned_process(p)
            code = p.returncode
        except BaseException:
            stop_owned_process(p)
            raise
    return {'returncode': code, 'timed_out': timed_out, 'wall_seconds': time.monotonic() - start}


def stop_owned_process(process: subprocess.Popen):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=10)
