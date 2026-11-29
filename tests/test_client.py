"""Client-driven integration tests; server/runtime data stays in temp folders.

Run: python3 -m unittest discover -s tests -v
"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import select
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auth import add_user
from client import FileClient, ServerError
from protocol import ProtocolError, recv_msg, send_msg

ROOT = Path(__file__).resolve().parents[1]
USERNAME = 'test-user'
PASSWORD = ' test password with spaces '


def generate_test_certificates(directory):
    directory = Path(directory)
    extensions = directory / 'server.ext'
    extensions.write_text(
        'basicConstraints=critical,CA:FALSE\n'
        'keyUsage=critical,digitalSignature,keyEncipherment\n'
        'extendedKeyUsage=serverAuth\n'
        'authorityKeyIdentifier=keyid\n'
        'subjectAltName=DNS:localhost,IP:127.0.0.1\n'
    )
    request = ['openssl', 'req', '-newkey', 'rsa:2048', '-nodes', '-config', os.devnull]
    commands = [
        [*request, '-x509', '-days', '1', '-subj', f'/CN=Test {name}',
         '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0',
         '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
         '-addext', 'subjectKeyIdentifier=hash',
         '-keyout', f'{name}.key', '-out', f'{name}.crt']
        for name in ('ca', 'other-ca')
    ]
    commands.extend([
        [*request, '-new', '-subj', '/CN=localhost',
         '-keyout', 'server.key', '-out', 'server.csr'],
        ['openssl', 'x509', '-req', '-days', '1', '-in', 'server.csr',
         '-CA', 'ca.crt', '-CAkey', 'ca.key', '-extfile', extensions.name,
         '-out', 'server.crt'],
    ])
    for command in commands:
        subprocess.run(command, cwd=directory, check=True, capture_output=True)


class ClientIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.runtime.cleanup)
        generate_test_certificates(cls.runtime.name)
        users_db = Path(cls.runtime.name) / 'users.db'
        add_user(users_db, USERNAME, PASSWORD)
        ca_config = patch.dict(os.environ, CNT_TLS_CA=str(Path(cls.runtime.name) / 'ca.crt'))
        ca_config.start()
        cls.addClassCleanup(ca_config.stop)
        # Exercise the real server startup and file commands on an ephemeral
        # localhost port, without starting the interactive analysis menu.
        script = """
import server
server.host = '127.0.0.1'
server.port = 0
server.analysis_menu = lambda: None
server.main()
"""
        env = dict(os.environ, PYTHONPATH=str(ROOT),
                   CNT_TLS_CERT='server.crt', CNT_TLS_KEY='server.key',
                   CNT_USERS_DB=str(users_db),
                   CNT_DATA_DIR=cls.runtime.name,
                   ANALYSIS_STATS_FILE=str(Path(cls.runtime.name) / 'stats.json'))
        cls.log = tempfile.TemporaryFile(mode='w+')
        cls.process = subprocess.Popen(
            [sys.executable, '-u', '-c', script], cwd=cls.runtime.name,
            env=env, stdout=subprocess.PIPE, stderr=cls.log, text=True)
        startup = cls.process.stdout.readline()
        if not startup.startswith('[*] Server listening on '):
            cls.log.seek(0)
            raise RuntimeError(f'Server failed to start: {startup}{cls.log.read()}')
        cls.port = int(startup.rsplit(':', 1)[1])
        # Drain server prints so a full pipe cannot stall a transfer.
        cls.drain = threading.Thread(
            target=lambda: list(cls.process.stdout), daemon=True)
        cls.drain.start()

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        cls.process.wait(timeout=5)
        cls.drain.join(timeout=5)
        cls.process.stdout.close()
        cls.log.close()

    def setUp(self):
        self.local = tempfile.TemporaryDirectory()
        self.addCleanup(self.local.cleanup)
        self.folder = Path(self.local.name)
        self.client = self.new_client()
        self.addCleanup(self.client.disconnect)

    def new_client(self, confirm=True):
        client = FileClient(confirm=lambda _: confirm, output=lambda _: None)
        client.connect('127.0.0.1', self.port, username=USERNAME, password=PASSWORD)
        return client

    def source(self, name, data=b'hello\x00world\xff' * 10000):
        path = self.folder / name
        path.write_bytes(data)
        return path

    def test_operations_spaces_nested_paths_and_empty_file(self):
        self.client.command('subfolder create integration')
        source = self.source('my notes.txt')
        self.client.upload(source, 'integration/my notes.txt')
        self.assertIn('integration/my notes.txt', self.client.command('dir'))
        target = self.client.download('integration/my notes.txt', self.folder / 'copy.txt')
        self.assertEqual(source.read_bytes(), target.read_bytes())
        self.client.command('delete integration/my notes.txt')
        self.client.command('subfolder delete integration')
        empty = self.source('empty.txt', b'')
        self.client.upload(empty)
        self.assertEqual(self.client.download('empty.txt', self.folder / 'empty-copy').stat().st_size, 0)

    def test_overwrite_cancel_then_accept_keeps_session_synchronized(self):
        source = self.source('overwrite.txt', b'original')
        self.client.upload(source)
        source.write_bytes(b'replacement')
        self.client.confirm = lambda _: False
        with self.assertRaises(ServerError):
            self.client.upload(source)
        self.client.command('dir')
        target = self.client.download('overwrite.txt', self.folder / 'saved.txt')
        self.assertEqual(target.read_bytes(), b'original')
        with self.assertRaises(ServerError):
            self.client.download('overwrite.txt', target)
        self.assertEqual(target.read_bytes(), b'original')
        self.client.command('dir')
        self.client.confirm = lambda _: True
        self.client.upload(source)
        self.client.download('overwrite.txt', target)
        self.assertEqual(target.read_bytes(), b'replacement')

    def test_local_destination_failure_cancels_before_go(self):
        self.client.upload(self.source('prepare.txt'))
        blocker = self.source('not-a-folder', b'keep')
        with self.assertRaises(ServerError):
            self.client.download('prepare.txt', blocker / 'copy.txt')
        self.assertEqual(blocker.read_bytes(), b'keep')
        self.client.command('dir')

    def test_missing_and_unsupported_files_do_not_break_session(self):
        with self.assertRaises(FileNotFoundError):
            self.client.upload(self.folder / 'absent.txt')
        with self.assertRaises(ServerError):
            self.client.upload(self.source('unsupported.exe'))
        with self.assertRaises(ServerError):
            self.client.download('absent.txt', self.folder / 'absent.txt')
        with self.assertRaises(ServerError):
            self.client.command('delete absent.txt')
        self.client.command('dir')
        self.assertFalse((self.folder / 'absent.txt').exists())

    def test_25mb_round_trip_and_three_client_downloads_match_hash(self):
        source = self.folder / 'large.txt'
        with source.open('wb') as stream:
            for _ in range(25):
                stream.write(b'network-test-1234' * 62500)  # 1,000,000 bytes
        expected = hashlib.sha256(source.read_bytes()).hexdigest()
        self.client.upload(source)

        def download(index):
            client = self.new_client()
            try:
                path = client.download('large.txt', self.folder / f'copy-{index}.txt')
                return hashlib.sha256(path.read_bytes()).hexdigest()
            finally:
                client.disconnect()

        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(download, range(3))), [expected] * 3)

    def test_disconnect_and_reconnect(self):
        self.client.disconnect()
        with self.assertRaises(ValueError):
            self.client.command('dir')
        self.client.connect('127.0.0.1', self.port, username=USERNAME, password=PASSWORD)
        self.client.command('dir')

    def test_login_rejects_wrong_credentials_and_leaves_client_disconnected(self):
        messages = []
        client = FileClient(output=messages.append)
        self.addCleanup(client.disconnect)
        for username, password in ((USERNAME, 'wrong password'), ('unknown', PASSWORD)):
            with self.assertRaisesRegex(ServerError, 'Invalid username or password'):
                client.connect('127.0.0.1', self.port, username=username, password=password)
            self.assertIsNone(client.sock)
        self.assertEqual(messages, [])
        client.connect('127.0.0.1', self.port, username=USERNAME, password=PASSWORD)
        client.command('dir')

    def test_file_commands_require_login_and_server_closes_after_three_rejections(self):
        context = ssl.create_default_context(cafile=os.environ['CNT_TLS_CA'])
        with socket.create_connection(('127.0.0.1', self.port), timeout=3) as raw:
            with context.wrap_socket(raw, server_hostname='127.0.0.1') as sock:
                send_msg(sock, 'dir')
                self.assertEqual(recv_msg(sock), 'ERR Login required.')
                for _ in range(2):
                    send_msg(sock, f'login {USERNAME} wrong password')
                    self.assertEqual(recv_msg(sock), 'ERR Invalid username or password.')
                self.assertIsNone(recv_msg(sock))

    def test_connect_rejects_untrusted_certificate(self):
        messages = []
        client = FileClient(output=messages.append)
        self.addCleanup(client.disconnect)
        wrong_ca = str(Path(self.runtime.name) / 'other-ca.crt')
        with patch.dict(os.environ, CNT_TLS_CA=wrong_ca), patch('builtins.input') as prompt:
            with self.assertRaises(ssl.SSLCertVerificationError):
                client.connect('127.0.0.1', self.port)
            prompt.assert_not_called()
        self.assertIsNone(client.sock)
        self.assertEqual(messages, [])
        client.connect('127.0.0.1', self.port, username=USERNAME, password=PASSWORD)
        client.command('dir')

    def test_connect_rejects_hostname_mismatch(self):
        messages = []
        client = FileClient(output=messages.append)
        self.addCleanup(client.disconnect)
        with socket.create_connection(('127.0.0.1', self.port), timeout=3) as sock:
            with patch('client.socket.create_connection', return_value=sock), \
                 patch('builtins.input') as prompt:
                with self.assertRaises(ssl.SSLCertVerificationError):
                    client.connect('wrong.example', self.port)
                prompt.assert_not_called()
        self.assertIsNone(client.sock)
        self.assertEqual(messages, [])
        client.connect('localhost', self.port, username=USERNAME, password=PASSWORD)
        client.command('dir')

    def test_server_rejects_plain_tcp_then_accepts_valid_client(self):
        with socket.create_connection(('127.0.0.1', self.port), timeout=3) as sock:
            send_msg(sock, 'dir')
            try:
                response = sock.recv(1)
            except ConnectionResetError:
                pass  # A rejected TLS record can cause a TCP reset.
            else:
                self.assertEqual(response, b'')

        client = self.new_client()
        self.addCleanup(client.disconnect)
        client.command('dir')

    def test_stalled_handshake_does_not_block_valid_client(self):
        with socket.create_connection(('127.0.0.1', self.port), timeout=3) as stalled:
            stalled.sendall(b'\x16\x03\x03')  # Incomplete TLS record header.
            client = self.new_client()
            self.addCleanup(client.disconnect)
            client.command('dir')
            self.assertFalse(select.select([stalled], [], [], 0)[0],
                             'The valid client had to wait for the stalled handshake to close.')
            stalled.settimeout(12)
            self.assertEqual(stalled.recv(1), b'')

        client.command('dir')

    def test_connect_does_not_fall_back_to_plain_tcp(self):
        messages = []
        client = FileClient(output=messages.append)
        self.addCleanup(client.disconnect)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            address = listener.getsockname()
            with socket.create_connection(address, timeout=3) as sock:
                peer, _ = listener.accept()
                with peer:
                    peer.sendall(b'Plain TCP response\n')
                    with patch('client.socket.create_connection', return_value=sock) as connect:
                        with self.assertRaises(ssl.SSLError):
                            client.connect(*address)
                        connect.assert_called_once()
        self.assertIsNone(client.sock)
        self.assertEqual(messages, [])

    def test_cli_commands_and_confirmation(self):
        source = self.source('cli.txt', b'CLI round trip')
        target = self.folder / 'cli-copy.txt'
        commands = '\n'.join([
            'help', f'connect 127.0.0.1 {self.port}', USERNAME, PASSWORD,
            f'upload "{source}"', f'upload "{source}"', 'no',
            'dir', f'download cli.txt --output "{target}"',
            'delete cli.txt', 'disconnect', 'quit', ''])
        result = subprocess.run([sys.executable, str(ROOT / 'client.py')],
                                input=commands, text=True, capture_output=True,
                                start_new_session=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        self.assertIn('Upload cancelled', result.stdout)
        self.assertEqual(target.read_bytes(), source.read_bytes())


class BrokenPeerTests(unittest.TestCase):
    def run_peer(self, handler):
        left, right = socket.socketpair()
        left.settimeout(0.2)
        right.settimeout(2)
        client = FileClient(output=lambda _: None)
        client.sock = left
        self.addCleanup(client.disconnect)
        errors = []

        def run():
            try:
                with right:
                    handler(right)
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=run)
        thread.start()

        def finish():
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
            self.assertFalse(errors, errors)

        self.addCleanup(finish)
        return client

    def test_interrupted_download_preserves_existing_file_and_cleans_partial(self):
        def peer(sock):
            recv_msg(sock)
            send_msg(sock, 'SIZE 100')
            self.assertEqual(recv_msg(sock), 'GO')
            sock.sendall(b'short')

        client = self.run_peer(peer)
        client.confirm = lambda _: True
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'saved.txt'
            target.write_bytes(b'original')
            with self.assertRaises(ConnectionError):
                client.download('saved.txt', target)
            self.assertIsNone(client.sock)
            self.assertEqual(target.read_bytes(), b'original')
            self.assertEqual(list(Path(folder).iterdir()), [target])

    def test_malformed_reply_closes_session(self):
        def peer(sock):
            recv_msg(sock)
            send_msg(sock, 'SIZE -10')

        client = self.run_peer(peer)
        with self.assertRaises(ProtocolError):
            client.download('bad.txt')
        self.assertIsNone(client.sock)

    def test_upload_disconnect_closes_session(self):
        def peer(sock):
            recv_msg(sock)
            send_msg(sock, 'READY')
            sock.recv(1024)

        client = self.run_peer(peer)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'upload.txt'
            source.write_bytes(b'x' * (4 * 1024 * 1024))
            with self.assertRaises(OSError):
                client.upload(source)
            self.assertIsNone(client.sock)

    def test_final_error_does_not_publish_download(self):
        def peer(sock):
            recv_msg(sock)
            send_msg(sock, 'SIZE 3')
            self.assertEqual(recv_msg(sock), 'GO')
            sock.sendall(b'new')
            send_msg(sock, 'ERR Transfer rejected')
            self.assertEqual(recv_msg(sock), 'dir')
            send_msg(sock, 'OK still connected')

        client = self.run_peer(peer)
        client.confirm = lambda _: True
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'saved.txt'
            target.write_bytes(b'original')
            with self.assertRaises(ServerError):
                client.download('saved.txt', target)
            self.assertEqual(target.read_bytes(), b'original')
            self.assertEqual(list(Path(folder).iterdir()), [target])
            self.assertEqual(client.command('dir'), 'still connected')

    def test_stalled_download_times_out_and_cleans_partial(self):
        def peer(sock):
            recv_msg(sock)
            send_msg(sock, 'SIZE 100')
            self.assertEqual(recv_msg(sock), 'GO')
            self.assertEqual(sock.recv(1), b'')  # client times out and closes

        client = self.run_peer(peer)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(TimeoutError):
                client.download('stall.txt', Path(folder) / 'copy.txt')
            self.assertIsNone(client.sock)
            self.assertEqual(list(Path(folder).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
