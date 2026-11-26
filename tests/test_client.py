"""Client-driven integration tests; server/runtime data stays in temp folders.

Run: python3 -m unittest discover -s tests -v
"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import FileClient, ServerError
from protocol import ProtocolError, recv_msg, send_msg

ROOT = Path(__file__).resolve().parents[1]


class ClientIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = tempfile.TemporaryDirectory()
        # Exercise the real session handler and file commands on an ephemeral
        # localhost port, without starting the interactive analysis menu.
        script = """
import socket, threading
from server import handle_client
with socket.socket() as listener:
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    print(listener.getsockname()[1], flush=True)
    while True:
        connection, address = listener.accept()
        threading.Thread(target=handle_client, args=(connection, address), daemon=True).start()
"""
        import os
        env = dict(os.environ, PYTHONPATH=str(ROOT),
                   ANALYSIS_STATS_FILE=str(Path(cls.runtime.name) / 'stats.json'))
        cls.log = tempfile.TemporaryFile(mode='w+')
        cls.process = subprocess.Popen(
            [sys.executable, '-u', '-c', script], cwd=cls.runtime.name,
            env=env, stdout=subprocess.PIPE, stderr=cls.log, text=True)
        cls.port = int(cls.process.stdout.readline())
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
        cls.runtime.cleanup()

    def setUp(self):
        self.local = tempfile.TemporaryDirectory()
        self.addCleanup(self.local.cleanup)
        self.folder = Path(self.local.name)
        self.client = self.new_client()
        self.addCleanup(self.client.disconnect)

    def new_client(self, confirm=True):
        client = FileClient(confirm=lambda _: confirm, output=lambda _: None)
        client.connect('127.0.0.1', self.port)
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
        self.client.connect('127.0.0.1', self.port)
        self.client.command('dir')

    def test_cli_commands_and_confirmation(self):
        source = self.source('cli.txt', b'CLI round trip')
        target = self.folder / 'cli-copy.txt'
        commands = '\n'.join([
            'help', f'connect 127.0.0.1 {self.port}',
            f'upload "{source}"', f'upload "{source}"', 'no',
            'dir', f'download cli.txt --output "{target}"',
            'delete cli.txt', 'disconnect', 'quit', ''])
        result = subprocess.run([sys.executable, str(ROOT / 'client.py')],
                                input=commands, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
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
