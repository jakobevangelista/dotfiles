"""Small local app-server clients. Recovery never starts a model turn."""
import base64
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import time


def codex_home():
    return Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))).expanduser()


class Client:
    def initialize(self):
        self.counter = 0
        self.call('initialize', {'clientInfo': {'name': 'odin_sessions', 'version': '2'},
                                'capabilities': {'experimentalApi': True}})
        self.send({'method': 'initialized'})

    def call(self, method, params):
        # In particular, do not let a restore helper accidentally start work.
        allowed = {'initialize', 'thread/loaded/list', 'thread/read', 'thread/fork',
                   'thread/name/set', 'thread/goal/clear', 'thread/turns/list'}
        if method not in allowed:
            raise ValueError('Recovery RPC is not allowed: ' + method)
        self.counter += 1
        self.send({'id': self.counter, 'method': method, 'params': params})
        deadline = time.monotonic() + 45
        while True:
            message = self.receive(deadline)
            if message.get('id') == self.counter:
                if 'error' in message:
                    raise RuntimeError(method + ': ' + json.dumps(message['error']))
                return message['result']

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class LocalClient(Client):
    """Read the already-running daemon through its private Unix websocket."""
    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(15)
        try:
            self.socket.connect(str(path))
            key = base64.b64encode(os.urandom(16)).decode()
            self.socket.sendall(('GET / HTTP/1.1\r\nHost: localhost\r\n'
                'Upgrade: websocket\r\nConnection: Upgrade\r\n'
                f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
            self.stream = self.socket.makefile('rb')
            header = b''
            while not header.endswith(b'\r\n\r\n'):
                header += self.read_exact(1)
                if len(header) > 16384:
                    raise RuntimeError('Invalid Codex websocket handshake')
            if not header.startswith(b'HTTP/1.1 101 '):
                raise RuntimeError('Codex control socket refused its websocket handshake')
            self.initialize()
        except Exception:
            self.close()
            raise

    def read_exact(self, size):
        data = self.stream.read(size)
        if len(data) != size:
            raise RuntimeError('Codex control socket closed')
        return data

    def frame(self, data, opcode=1):
        mask = os.urandom(4)
        length = len(data)
        size = bytes([128 | length]) if length < 126 else (
            bytes([254]) + struct.pack('!H', length) if length < 65536
            else bytes([255]) + struct.pack('!Q', length))
        self.socket.sendall(bytes([128 | opcode]) + size + mask
                           + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))

    def send(self, message):
        self.frame(json.dumps(message).encode())

    def receive(self, deadline):
        data = b''
        while True:
            self.socket.settimeout(max(.01, deadline - time.monotonic()))
            header = self.read_exact(2)
            opcode, size = header[0] & 15, header[1] & 127
            if size == 126:
                size = struct.unpack('!H', self.read_exact(2))[0]
            elif size == 127:
                size = struct.unpack('!Q', self.read_exact(8))[0]
            if size + len(data) > 32 * 1024 * 1024:
                raise RuntimeError('Codex control response is unexpectedly large')
            mask = self.read_exact(4) if header[1] & 128 else None
            payload = self.read_exact(size)
            if mask:
                payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
            if opcode == 8:
                raise RuntimeError('Codex control socket closed')
            if opcode == 9:
                self.frame(payload, 10)
                continue
            if opcode == 10:
                continue
            data += payload
            if header[0] & 128:
                return json.loads(data)

    def close(self):
        if hasattr(self, 'stream'):
            self.stream.close()
        self.socket.close()


class IsolatedClient(Client):
    """Run a separate server against copied data, without auth or plugins."""
    def __init__(self, executable, directory):
        self.directory = Path(directory)
        env = {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'LC_ALL', 'TZ')}
        for key, name in [('HOME', 'home'), ('CODEX_HOME', 'codex'),
                          ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'),
                          ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
                          ('XDG_RUNTIME_DIR', 'run'), ('TMPDIR', 'tmp')]:
            path = self.directory / name
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            env[key] = str(path)
        self.log = (self.directory / 'server.log').open('a')
        self.process = subprocess.Popen([str(executable), 'app-server', '--stdio'],
            cwd=self.directory, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self.log)
        self.buffer = b''
        try:
            self.initialize()
        except Exception:
            self.close()
            raise

    def send(self, message):
        self.process.stdin.write((json.dumps(message) + '\n').encode())
        self.process.stdin.flush()

    def receive(self, deadline):
        while b'\n' not in self.buffer:
            if not select.select([self.process.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                raise RuntimeError('Timed out waiting for isolated Codex server')
            data = os.read(self.process.stdout.fileno(), 1024 * 1024)
            if not data:
                raise RuntimeError('Isolated Codex server exited; see ' + str(self.directory / 'server.log'))
            self.buffer += data
        line, self.buffer = self.buffer.split(b'\n', 1)
        return json.loads(line)

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.process.stdout.close()
        self.log.close()
