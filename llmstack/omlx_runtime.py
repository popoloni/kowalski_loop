"""Observe an external oMLX listener without taking ownership of its process."""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import psutil

from .m4.common import LocalError


def assert_safe_reattach(identity, previous):
    """Reject reuse of a server whose previous generation may still be running.

    This inspects recorded identity only. A disconnected HTTP request is not
    proof of server-side cancellation, and Kowalski never terminates oMLX.
    """
    if (not isinstance(previous, dict)
            or previous.get('backend_ownership') != 'external'
            or not (previous.get('generation_state_uncertain') or previous.get('in_flight'))):
        return
    born = previous.get('backend_create_time')
    if (identity['pid'] == previous.get('backend_pid')
            and type(born) in (int, float)
            and abs(identity['create_time'] - born) < .01):
        raise LocalError('The previous Kowalski session left an uncertain or in-flight generation '
                         'on this same external oMLX process. An HTTP timeout or disconnection '
                         'does not cancel server-side generation. Deliberately restart the external '
                         'oMLX server before reattaching; Kowalski has not terminated it.', 503)


def listener_identity(model):
    """Bind telemetry to the listening PID/create time, never to a process name."""
    endpoint = urlsplit(model['base_url'])
    addresses = {endpoint.hostname}
    if endpoint.hostname == 'localhost':
        addresses = {'127.0.0.1', '::1'}
    port = endpoint.port or 80
    candidates = []
    for process in psutil.process_iter(['pid', 'uids']):
        try:
            if process.uids().real != os.getuid():
                continue
            connections = process.net_connections(kind='tcp')
            if any(c.status == psutil.CONN_LISTEN and c.laddr.port == port
                   and c.laddr.ip in addresses for c in connections):
                candidates.append({'pid': process.pid, 'create_time': process.create_time()})
        except (psutil.Error, OSError):
            continue
    if len(candidates) != 1:
        raise LocalError('Cannot identify exactly one same-user loopback oMLX listener. '
                         'External process accounting is required; no server was started or stopped.', 503)
    return candidates[0]


def assert_listener(model, identity):
    """A restart or a new listener needs deliberate reattachment."""
    endpoint = urlsplit(model['base_url'])
    addresses = {'127.0.0.1', '::1'} if endpoint.hostname == 'localhost' else {endpoint.hostname}
    try:
        process = psutil.Process(identity['pid'])
        valid = (process.uids().real == os.getuid()
                 and abs(process.create_time() - identity['create_time']) < .01
                 and any(c.status == psutil.CONN_LISTEN
                         and c.laddr.port == (endpoint.port or 80) and c.laddr.ip in addresses
                         for c in process.net_connections(kind='tcp')))
    except (psutil.Error, OSError, KeyError):
        valid = False
    if not valid:
        raise LocalError('External oMLX listener identity changed or is no longer observable. '
                         'Restart the Kowalski attachment; oMLX was not terminated.', 503)
