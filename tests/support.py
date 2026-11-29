#tests/support.py
#Shared setup for the tests. It starts the real server once, inside the test process, on a
#free localhost port, with a throwaway TLS certificate and test account. Everything the server
#stores goes to a temporary folder (CNT_DATA_DIR), so the tests never touch the project's
#server_storage/, server_registry.json, secrets/ or stats file.
#
#Import this module before anything that imports file_commands, because file_commands
#reads CNT_DATA_DIR when it is first imported.

import atexit
import hashlib
import itertools
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

assert 'file_commands' not in sys.modules, 'import tests.support before file_commands'

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

DATA_DIR = tempfile.mkdtemp(prefix='cnt_tests_')
os.environ['CNT_DATA_DIR'] = DATA_DIR
#analysis.py (Nathan) saves its events here instead of network_stats.json in the current folder,
#so test runs never mix with real measurements
STATS_FILE = os.path.join(DATA_DIR, 'network_stats.json')
os.environ['ANALYSIS_STATS_FILE'] = STATS_FILE
STORAGE = os.path.join(DATA_DIR, 'server_storage')
atexit.register(shutil.rmtree, DATA_DIR, ignore_errors=True)

#leftovers from a "crashed" server, planted before it loads so the startup cleanup can be tested
LEFTOVERS = [os.path.join(STORAGE, 'crashed.mp4.part'), os.path.join(STORAGE, 'old', 'crashed.txt.part')]
KEPT_FILE = os.path.join(STORAGE, 'vid999')  #a real stored file, which the cleanup must not touch
os.makedirs(os.path.join(STORAGE, 'old'))
for path in LEFTOVERS + [KEPT_FILE]:
    with open(path, 'wb') as f:
        f.write(b'left over from an earlier run')

#--- TLS certificate and test account ---------------------------------------------------


def _find_openssl():
    '''openssl from PATH, or the copy that comes with Git for Windows. Git's folder is then
    added to PATH, so tests/test_client.py, which runs plain "openssl", finds it too'''
    found = shutil.which('openssl')
    if found:
        return found
    #Git has two copies. The one in usr\bin can't open "nul" (os.devnull, used below)
    git_openssl = r'C:\Program Files\Git\mingw64\bin\openssl.exe'
    if os.path.exists(git_openssl):
        os.environ['PATH'] = os.path.dirname(git_openssl) + os.pathsep + os.environ['PATH']
        return git_openssl
    raise RuntimeError('The tests need the openssl command: install OpenSSL or Git, or add it to PATH.')


TLS_DIR = os.path.join(DATA_DIR, 'tls')
os.makedirs(TLS_DIR)
subprocess.run([_find_openssl(), 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1',
                '-keyout', 'server.key', '-out', 'server.crt', '-config', os.devnull],
               cwd=TLS_DIR, check=True, capture_output=True)
os.environ['CNT_TLS_CERT'] = os.path.join(TLS_DIR, 'server.crt')
os.environ['CNT_TLS_KEY'] = os.path.join(TLS_DIR, 'server.key')

import auth  # noqa: E402

#A real login hashes the password 600,000 times on purpose (about 0.2 s). This suite logs in
#a few hundred times, so its test classes use a cheaper hash while they run (see ServerTest).
#tests/test_client.py runs its own server, which always uses the real one.
TEST_HASH_ITERATIONS = 1_000
USERNAME, PASSWORD = 'tester', 'correct horse battery staple'
USERS_DB = os.path.join(DATA_DIR, 'users.db')
with mock.patch.object(auth, 'PBKDF2_ITERATIONS', TEST_HASH_ITERATIONS):
    auth.add_user(Path(USERS_DB), USERNAME, PASSWORD)
os.environ['CNT_USERS_DB'] = USERS_DB

import file_commands as fc  # noqa: E402
import server  # noqa: E402
from protocol import recv_msg, send_msg  # noqa: E402

server.analysis_menu = lambda: None  #the server's console menu would wait for keyboard input

MB = 1024 * 1024

#--- server log ------------------------------------------------------------------------
#The server reports with print(). Replacing print inside its two modules keeps the test
#output clean and lets tests check what was logged. Set CNT_TEST_LOG=1 to also see it.
_log_lines = []
_log_lock = threading.Lock()
_show_log = os.environ.get('CNT_TEST_LOG') == '1'


def _capture_print(*args, **kwargs):
    line = ' '.join(str(a) for a in args)
    with _log_lock:
        _log_lines.append(line)
    if _show_log:
        print(line, file=sys.stderr)


server.print = _capture_print
fc.print = _capture_print

#--- crashed threads -------------------------------------------------------------------
#handle_client should catch everything. If a client thread dies anyway, record it so the
#test that caused it fails.
thread_crashes = []
_default_hook = threading.excepthook


def _record_crash(args):
    thread_crashes.append(f'{args.exc_type.__name__}: {args.exc_value}')
    _default_hook(args)


threading.excepthook = _record_crash

#--- the server ------------------------------------------------------------------------
HOST = '127.0.0.1'
with socket.socket() as _probe:
    _probe.bind((HOST, 0))
    PORT = _probe.getsockname()[1]
server.host, server.port = HOST, PORT
_server_started = False


def start_server():
    '''starts the shared server the first time it is called, then waits until it accepts'''
    global _server_started
    if _server_started:
        return
    threading.Thread(target=server.main, daemon=True, name='test-server').start()
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            socket.create_connection((HOST, PORT), timeout=1).close()
            _server_started = True
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError('the test server did not start')


#--- small helpers ---------------------------------------------------------------------
_numbers = itertools.count(1)


def unique(name):
    '''all tests share one server, so each test gives its files their own names'''
    stem, ext = os.path.splitext(name)
    return f'{stem}_{next(_numbers)}{ext}'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stored_path(name):
    '''where the server keeps name on disk, e.g. .../server_storage/txt004'''
    return os.path.join(os.path.dirname(fc.safe_path(name)), fc.registry['files'][name])


def stored_bytes(name):
    with open(stored_path(name), 'rb') as f:
        return f.read()


def is_claimed(name):
    '''True while an upload, download or delete is using the file'''
    return fc.safe_path(name) in fc.in_use


def wait_until(condition, seconds=6):
    '''polls condition until it is true, or gives up after seconds'''
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def generated_blocks(size):
    '''yields size bytes in 1 MB blocks without holding them all in memory. Every block
    starts with its own number, so a block landing in the wrong place changes the hash'''
    block = os.urandom(MB)
    for i in range(0, size, MB):
        piece = struct.pack('>Q', i // MB) + block[8:]
        yield piece[:min(MB, size - i)]


def file_sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(MB), b''):
            h.update(chunk)
    return h.hexdigest()


def peak_memory_mb():
    '''the most memory this process has used so far, in MB'''
    if sys.platform == 'win32':
        import ctypes
        import ctypes.wintypes as wt

        class Counters(ctypes.Structure):
            _fields_ = [('cb', wt.DWORD), ('PageFaultCount', wt.DWORD)] + [(n, ctypes.c_size_t) for n in (
                'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage',
                'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage')]

        kernel32, psapi = ctypes.WinDLL('kernel32'), ctypes.WinDLL('psapi')
        kernel32.GetCurrentProcess.restype = wt.HANDLE  #without this the 64-bit handle gets cut short
        psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(Counters), wt.DWORD]
        psapi.GetProcessMemoryInfo.restype = wt.BOOL
        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            raise OSError('GetProcessMemoryInfo failed')
        return counters.PeakWorkingSetSize / MB
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / MB if sys.platform == 'darwin' else peak / 1024  #bytes on macOS, KB on Linux


#--- a minimal client ------------------------------------------------------------------
#These tests check the server, so the test client doesn't check the server's certificate.
#tests/test_client.py checks that client.py does.
CLIENT_TLS = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
CLIENT_TLS.check_hostname = False
CLIENT_TLS.verify_mode = ssl.CERT_NONE


class Client:
    '''speaks the protocol in PROTOCOL.md like client.py, but with no user prompts.
    By default it connects with TLS and logs in as the test account'''

    def __init__(self, timeout=30, rcvbuf=None, tls=True, login=True):
        raw = socket.socket()
        if rcvbuf:
            raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        raw.settimeout(timeout)
        raw.connect((HOST, PORT))
        self.sock = CLIENT_TLS.wrap_socket(raw) if tls else raw
        if tls and login:
            reply = self.command(f'login {USERNAME} {PASSWORD}')
            if reply != 'OK Logged in.':
                raise AssertionError(f'test login failed: {reply}')

    def close(self):
        self.sock.close()

    def send(self, text):
        send_msg(self.sock, text)

    def recv(self):
        return recv_msg(self.sock)

    def command(self, text):
        '''sends one message and returns the next one the server sends back'''
        self.send(text)
        return self.recv()

    def start_upload(self, name, size, answer='yes'):
        '''sends the upload command and answers EXISTS if asked. Returns READY, or the reply that ended it'''
        reply = self.command(f'upload {name} {size}')
        if reply == 'EXISTS':
            reply = self.command(answer)
        return reply

    def upload(self, name, data, answer='yes'):
        '''the whole upload conversation; returns the final reply'''
        reply = self.start_upload(name, len(data), answer)
        if reply != 'READY':
            return reply
        self.sock.sendall(data)
        return self.recv()

    def start_download(self, name):
        '''returns the size from SIZE as an int, or the ERR reply as a string'''
        reply = self.command(f'download {name}')
        return int(reply.split()[1]) if reply.startswith('SIZE ') else reply

    def finish_download(self, size):
        '''sends GO, reads the file bytes, then the final reply. Returns (reply, SHA-256 of the
        bytes). Hashing as the bytes arrive keeps memory flat even for 2 GB files'''
        self.send('GO')
        h, received = hashlib.sha256(), 0
        while received < size:
            chunk = self.sock.recv(min(MB, size - received))
            if not chunk:
                raise ConnectionError('the server closed the connection in the middle of a download')
            h.update(chunk)
            received += len(chunk)
        return self.recv(), h.hexdigest()

    def download(self, name):
        '''the whole download conversation; returns (final reply, SHA-256 or None)'''
        size = self.start_download(name)
        if isinstance(size, str):
            return size, None
        return self.finish_download(size)

    def closed_by_server(self, seconds=6):
        '''True if the server closes this connection within seconds'''
        self.sock.settimeout(seconds)
        try:
            return self.sock.recv(1) == b''
        except socket.timeout:
            return False
        except (ConnectionError, ssl.SSLError):  #closed while unread bytes were still on their way
            return True


class ServerTest(unittest.TestCase):
    '''Base class for tests that talk to the server. After each test it closes the test's
    clients and checks that the server let go of every file and connection, and that
    no client thread crashed.'''

    @classmethod
    def setUpClass(cls):
        start_server()
        #only while this class runs, so other test files keep the real login hash
        cheap_hash = mock.patch.object(auth, 'PBKDF2_ITERATIONS', TEST_HASH_ITERATIONS)
        cheap_hash.start()
        cls.addClassCleanup(cheap_hash.stop)

    def setUp(self):
        self._clients = []
        self._crashes_before = len(thread_crashes)
        with _log_lock:
            self._log_start = len(_log_lines)

    def connect(self, **options):
        client = Client(**options)
        self._clients.append(client)
        return client

    def server_log(self):
        '''what the server printed since this test started'''
        with _log_lock:
            return '\n'.join(_log_lines[self._log_start:])

    def assert_logged(self, text, seconds=3):
        '''the server closes a connection before it prints why, so give the line a moment'''
        self.assertTrue(wait_until(lambda: text in self.server_log(), seconds),
                        f'{text!r} not in the server log:\n{self.server_log()}')

    def tearDown(self):
        for client in self._clients:
            client.close()
        self.assertTrue(wait_until(lambda: not fc.in_use, 10), f'files still claimed: {fc.in_use}')
        self.assertTrue(wait_until(lambda: not server.clients, 10), f'connections still open: {list(server.clients)}')
        self.assertEqual(thread_crashes[self._crashes_before:], [], 'a client thread crashed')
