"""Loopback-only DNS and TLS listeners for two independent test applications."""
import os
import re
import socket

from app.federation import runtime


def create_app():
    peer = os.environ['DRG_TEST_NOTE_PEER']
    if not re.fullmatch(r'https://(alice|bob)\.example:\d+', peer):
        raise ValueError('Expected a disposable note-sharing peer')

    resolve = socket.getaddrinfo

    def local_dns(host, *args, **kwargs):
        if host in ('alice.example', 'bob.example'):
            host = '127.0.0.1'
        return resolve(host, *args, **kwargs)

    # Keep both the web app and its dedicated mTLS port off the LAN.
    listener = runtime.listener_class()

    class LocalListener(listener):
        def __init__(self, host, *args, **kwargs):
            super().__init__('127.0.0.1', *args, **kwargs)

    socket.getaddrinfo = local_dns
    runtime.listener_class = lambda: LocalListener
    from app import main
    main.federation_service.transport.private_origins = {peer: frozenset({'127.0.0.1'})}
    return main.app
