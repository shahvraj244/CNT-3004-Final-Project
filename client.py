#!/usr/bin/env python3
"""Interactive file-sharing client. Text uses protocol.py; files use raw bytes.

Run python3 client.py, then type help. Connections use verified TLS.
"""

import os
from pathlib import Path, PurePosixPath
import shlex
import socket
import ssl
import tempfile
import time
from contextlib import contextmanager
from getpass import getpass

from protocol import ProtocolError, recv_msg, send_msg, valid_username

CHUNK_SIZE = 65536
CONNECT_TIMEOUT = 10
IO_TIMEOUT = 30  # per blocking socket operation, not the total transfer duration

HELP = """Commands:
  connect <server host or IP> <port>
  upload <local file> [--remote <server path>]
  download <server path> [--output <local file>]
  delete <server path>
  dir
  subfolder create|delete <server folder>
  disconnect
  help
  quit

Quote paths containing spaces, for example upload "my notes.txt".
Uploads use the local basename by default; downloads go into downloads/.
Existing files require confirmation. Create server folders before uploading.
Set CNT_TLS_CA to the CA certificate path before connecting.
Connect prompts for your username and password after verifying the server.
"""


class ServerError(Exception):
    """A complete ERR reply; the connection is still synchronized."""


class FileClient:
    """One sequential client session, also usable by client-driven tests."""

    def __init__(self, confirm=None, output=print):
        self.sock = None
        self.confirm = confirm or self._confirm
        self.output = output

    @staticmethod
    def _confirm(prompt):
        return input(prompt + ' [y/N]: ').strip().lower() in ('y', 'yes')

    def connect(self, host, port, *, username=None, password=None):
        if self.sock is not None:
            raise ValueError('Already connected. Use disconnect first.')
        if not 1 <= port <= 65535:
            raise ValueError('Port must be between 1 and 65535.')

        ca_path = os.environ.get('CNT_TLS_CA')
        if not ca_path:
            raise ValueError('Set CNT_TLS_CA to the trusted CA certificate path.')
        tls_context = ssl.create_default_context(cafile=ca_path)
        tls_context.minimum_version = ssl.TLSVersion.TLSv1_2

        sock = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock = tls_context.wrap_socket(sock, server_hostname=host)
            sock.settimeout(IO_TIMEOUT)
            if username is None:
                username = input('Username: ').strip()
            if not valid_username(username):
                raise ValueError('Use 1 to 64 non-whitespace characters for the username.')
            if password is None:
                password = getpass('Password: ')
            send_msg(sock, f'login {username} {password}')
            reply = recv_msg(sock)
            if reply is None:
                raise ConnectionError('Server closed the connection during login.')
            self._final(reply)
        except BaseException:
            sock.close()
            raise
        self.sock = sock
        self.output(f'Connected to {host}:{port}.')

    def disconnect(self):
        if self.sock is not None:
            sock, self.sock = self.sock, None
            sock.close()

    @contextmanager
    def _session(self):
        if self.sock is None:
            raise ValueError('Connect first: connect <server host or IP> <port>')
        try:
            yield
        except ServerError:
            raise  # a final ERR ends the command, not the connection
        except BaseException:
            # After any interrupted exchange, byte boundaries may be unknown.
            self.disconnect()
            raise

    def _reply(self):
        reply = recv_msg(self.sock)
        if reply is None:
            raise ConnectionError('Server closed the connection. Please reconnect.')
        return reply

    @staticmethod
    def _final(reply):
        status, separator, message = reply.partition(' ')
        if not separator or status not in ('OK', 'ERR'):
            raise ProtocolError(f'Expected final OK/ERR reply, received {reply!r}')
        if status == 'ERR':
            raise ServerError(message)
        return message

    @staticmethod
    def _remote(name):
        # The current server normalizes whitespace with split()/join(). Reject
        # names it cannot represent instead of silently addressing another file.
        if not name or name != ' '.join(name.split()) or '\x00' in name:
            raise ValueError('Server paths need single spaces and no control characters.')
        path = PurePosixPath(name)
        if path.is_absolute() or '..' in path.parts or name in ('.', '/'):
            raise ValueError('Use a relative server path without .. components.')
        return name

    def command(self, text):
        """Send only commands with a single final reply (never raw transfers)."""
        parts = text.split()
        if not parts or parts[0] not in ('dir', 'delete', 'subfolder', 'help'):
            raise ValueError('Use upload()/download() for file transfers.')
        with self._session():
            send_msg(self.sock, text)
            result = self._final(self._reply())
        self.output(result)
        return result

    def upload(self, local_file, remote=None):
        source = Path(local_file).expanduser()
        name = self._remote(remote if remote is not None else source.name)
        # Open before telling the server to expect bytes.
        with source.open('rb') as stream:
            if not source.is_file():
                raise ValueError('Upload source must be a regular file.')
            size = os.fstat(stream.fileno()).st_size
            with self._session():
                send_msg(self.sock, f'upload {name} {size}')
                reply = self._reply()
                if reply == 'EXISTS':
                    accepted = self.confirm(f'Overwrite {name} on the server?')
                    send_msg(self.sock, 'yes' if accepted else 'no')
                    reply = self._reply()
                if reply != 'READY':
                    self._final(reply)
                    raise ProtocolError('Expected READY before uploading.')
                self.output(f'Uploading {name} ({size:,} bytes)...')
                start = time.perf_counter()
                remaining = size
                while remaining:
                    chunk = stream.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        raise OSError('Local file shrank during upload.')
                    self.sock.sendall(chunk)
                    remaining -= len(chunk)
                result = self._final(self._reply())
                elapsed = time.perf_counter() - start
        self.output(result)
        self._transfer_summary(size, elapsed)
        return result

    def download(self, remote, output=None):
        name = self._remote(remote)
        destination = (Path(output).expanduser() if output is not None
                       else Path('downloads') / PurePosixPath(name).name)
        temporary = None
        with self._session():
            send_msg(self.sock, f'download {name}')
            reply = self._reply()
            if reply.startswith('ERR '):
                self._final(reply)
            status, _, raw_size = reply.partition(' ')
            if status != 'SIZE' or not raw_size.isascii() or not raw_size.isdigit():
                raise ProtocolError(f'Invalid download size: {reply!r}')
            size = int(raw_size)
            try:
                try:
                    if destination.exists() and not self.confirm(f'Overwrite {destination}?'):
                        send_msg(self.sock, 'CANCEL')
                        self._final(self._reply())
                        raise ProtocolError('Server accepted a cancelled download.')
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    # Unique temporary file in the same directory for atomic replace.
                    stream = tempfile.NamedTemporaryFile(
                        mode='wb', prefix='.download-', suffix='.part',
                        dir=destination.parent, delete=False)
                    temporary = Path(stream.name)
                except OSError as error:
                    # Server is still waiting for GO; cancel before reporting a
                    # local preparation failure, keeping the session usable.
                    send_msg(self.sock, 'CANCEL')
                    try:
                        self._final(self._reply())
                    except ServerError:
                        raise ServerError(f'Cannot prepare local download: {error}') from error
                    raise ProtocolError('Server accepted an unprepared download.')
                with stream:
                    send_msg(self.sock, 'GO')
                    self.output(f'Downloading {name} ({size:,} bytes)...')
                    start = time.perf_counter()
                    remaining = size
                    while remaining:
                        chunk = self.sock.recv(min(CHUNK_SIZE, remaining))
                        if not chunk:
                            raise ConnectionError('Connection lost before download completed.')
                        stream.write(chunk)
                        remaining -= len(chunk)
                    result = self._final(self._reply())
                temporary.replace(destination)
                temporary = None
                elapsed = time.perf_counter() - start
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        self.output(f'{result} Saved to {destination}.')
        self._transfer_summary(size, elapsed)
        return destination

    def _transfer_summary(self, size, elapsed):
        rate = size / elapsed / 1_000_000 if elapsed else 0
        self.output(f'{size:,} bytes in {elapsed:.3f} s ({rate:.2f} MB/s). '
                    'Client elapsed time includes the final reply.')


def _file_args(args, option):
    """Keep unquoted filename spaces compatible with the server protocol."""
    if option in args:
        index = args.index(option)
        name, target = ' '.join(args[:index]), ' '.join(args[index + 1:])
        if not name or not target:
            raise ValueError(f'A filename is needed on each side of {option}.')
        return name, target
    if not args:
        raise ValueError('A filename is required. Type help for usage.')
    return ' '.join(args), None


def main():
    client = FileClient()
    print('Cloud file-sharing client. Type help for commands.')
    try:
        while True:
            try:
                line = input('files> ')
            except (EOFError, KeyboardInterrupt):
                print()
                break
            try:
                words = shlex.split(line)
                if not words:
                    continue
                command, args = words[0].lower(), words[1:]
                if command in ('quit', 'exit') and not args:
                    break
                if command == 'help' and not args:
                    print(HELP)
                elif command == 'connect':
                    if len(args) != 2:
                        raise ValueError('Usage: connect <server host or IP> <port>')
                    client.connect(args[0], int(args[1]))
                elif command == 'disconnect' and not args:
                    client.disconnect()
                    print('Disconnected.')
                elif command == 'upload':
                    local, remote = _file_args(args, '--remote')
                    client.upload(local, remote)
                elif command == 'download':
                    remote, local = _file_args(args, '--output')
                    client.download(remote, local)
                elif command == 'dir' and not args:
                    client.command('dir')
                elif command == 'delete' and args:
                    client.command('delete ' + client._remote(' '.join(args)))
                elif command == 'subfolder' and len(args) == 2 and args[0] in ('create', 'delete'):
                    name = client._remote(args[1])
                    if ' ' in name:
                        raise ValueError('Server folder names cannot contain spaces.')
                    client.command(f'subfolder {args[0]} {name}')
                else:
                    raise ValueError('Unknown command or invalid arguments. Type help.')
            except (ValueError, ServerError) as error:
                print(f'Error: {error}')
            except (OSError, ProtocolError) as error:
                print(f'Error: {error}')
                if client.sock is None:
                    print('Disconnected. Use connect to reconnect.')
            except KeyboardInterrupt:
                client.disconnect()
                print('\nOperation interrupted; disconnected. You can reconnect.')
            except EOFError:
                break
    finally:
        client.disconnect()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
