"""Run the installed Headroom CLI with Python-layer local-only networking.

No package monkey-patching on disk, no second configuration. The supervisor
supplies the two ports derived from llmstack_config.json. This is defense in
 depth, NOT an OS sandbox for arbitrary native extensions or hostile code.
"""
from __future__ import annotations
import argparse
import errno
import functools
import json
import os
from pathlib import Path
import runpy
import socket
import sys


def install_network_guard(guard_port: int, listen_port: int, event_file: str | None = None):
    """Audit Python networking before imports; guard every HTTPX redirect hop."""
    def blocked(operation: str, host=None, port=None):
        # Do not record URLs, headers, tokens, payloads or arbitrary exceptions.
        record = {'event': 'egress_blocked', 'operation': operation,
                  'host': str(host)[:120] if host is not None else None,
                  'port': port if type(port) is int else None}
        if event_file:
            try:
                fd = os.open(event_file, os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0), 0o600)
                with os.fdopen(fd, 'a') as stream:
                    stream.write(json.dumps(record) + '\n')
            except OSError:
                pass
        raise PermissionError(errno.EPERM, 'Kowalski blocked a Headroom operation outside its configured local route: ' + operation)

    def audit(event, args):
        if event in ('socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyaddr'):
            host = args[0]
            if host not in (None, '127.0.0.1', b'127.0.0.1', 'localhost', b'localhost'):
                blocked('DNS', host)
        elif event in ('socket.connect', 'socket.bind', 'socket.sendto'):
            sock = args[0]
            address = args[-1]
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                port = listen_port if event == 'socket.bind' else guard_port
                if not isinstance(address, tuple) or address[:2] != ('127.0.0.1', port):
                    blocked(event, address[0] if isinstance(address, tuple) else None,
                            address[1] if isinstance(address, tuple) and len(address) > 1 else None)
            elif event != 'socket.bind':
                blocked(event + ':non-IP')
        elif event in ('subprocess.Popen', 'os.system', 'os.exec', 'os.posix_spawn'):
            # Do not let a child/re-exec silently escape the in-process guard.
            blocked('child_process')
    sys.addaudithook(audit)

    # uvloop performs networking in C. Keep Uvicorn on standard asyncio here.
    sys.modules['uvloop'] = None
    os.environ['HEADROOM_MALLOC_TUNING'] = '0'
    os.environ['_HEADROOM_MALLOC_TUNED'] = '1'

    try:
        import httpx
    except ImportError:
        return  # The CLI reports its own missing dependency; socket guard is active.

    def validate(request):
        url = request.url
        if url.scheme != 'http' or url.host != '127.0.0.1' or url.port != guard_port:
            blocked('HTTPX', url.host, url.port)
    # This checks each hop, including redirects, rather than just the initial URL.
    original_sync = httpx.Client._send_single_request
    original_async = httpx.AsyncClient._send_single_request
    @functools.wraps(original_sync)
    def send(client, request):
        validate(request)
        return original_sync(client, request)
    @functools.wraps(original_async)
    async def asend(client, request):
        validate(request)
        return await original_async(client, request)
    httpx.Client._send_single_request = send
    httpx.AsyncClient._send_single_request = asend


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable', required=True)
    parser.add_argument('--guard-port', required=True, type=int)
    parser.add_argument('--listen-port', required=True, type=int)
    parser.add_argument('--event-file')
    parser.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not 1024 <= args.guard_port <= 65535 or not 1024 <= args.listen_port <= 65535 or args.guard_port == args.listen_port:
        parser.error('distinct nonprivileged ports are required')
    executable = Path(args.executable).absolute()
    if not executable.is_file():
        parser.error('Headroom entry point is missing')
    rest = args.arguments[1:] if args.arguments[:1] == ['--'] else args.arguments
    if not rest or rest[0] != 'proxy':
        parser.error('only Headroom proxy is supported')
    install_network_guard(args.guard_port, args.listen_port, args.event_file)
    sys.argv = [str(executable), *rest]
    # Execute the installed CLI entry point with its own Python environment.
    runpy.run_path(str(executable), run_name='__main__')


if __name__ == '__main__':
    main()
