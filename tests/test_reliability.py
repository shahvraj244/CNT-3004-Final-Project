#tests/test_reliability.py
#What happens when things go wrong: full disks, clients that stall or vanish, bad messages,
#crashes and restarts. PROTOCOL.md ("When things go wrong") describes the expected behaviour.

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

from tests import support
from tests.support import MB, ServerTest, fc, server, sha, stored_bytes, unique
from protocol import HEADER, MAX_MESSAGE_SIZE, recv_exact


class Startup(unittest.TestCase):

    def test_leftover_part_files_are_removed(self):
        for path in support.LEFTOVERS:
            self.assertFalse(os.path.exists(path), path)

    def test_real_stored_files_survive_the_cleanup(self):
        self.assertTrue(os.path.exists(support.KEPT_FILE))

    def test_storage_follows_cnt_data_dir_not_the_current_folder(self):
        self.assertEqual(fc.STORAGE, support.STORAGE)
        self.assertEqual(fc.REGISTRY_FILE, os.path.join(support.DATA_DIR, 'server_registry.json'))
        self.assertTrue(os.path.isabs(fc.STORAGE))


class DiskSpace(ServerTest):

    def pretend_free_space(self, mb):
        real = shutil.disk_usage
        patcher = mock.patch.object(fc.shutil, 'disk_usage', lambda path: real(path)._replace(free=mb * MB))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_upload_that_would_fill_the_disk_is_refused_before_ready(self):
        self.pretend_free_space(50)
        c, name = self.connect(), unique('small.txt')
        self.assertEqual(c.command(f'upload {name} 1024'), 'ERR Not enough free space on the server.')
        self.assertTrue(c.command('help').startswith('OK'))  #no file bytes were expected, so still in step
        self.assertNotIn(name, fc.registry['files'])

    def test_an_upload_must_leave_100_mb_free(self):
        self.pretend_free_space(150)
        c = self.connect()
        self.assertEqual(c.command(f'upload {unique("big.mp4")} {60 * MB}'), 'ERR Not enough free space on the server.')
        name = unique('fits.mp4')
        self.assertEqual(c.start_upload(name, 40 * MB), 'READY')
        c.sock.sendall(bytes(40 * MB))
        self.assertTrue(c.recv().startswith('OK'))
        c.command(f'delete {name}')

    def test_upload_bigger_than_the_real_disk(self):
        self.assertEqual(self.connect().command(f'upload huge.mp4 {10 ** 15}'), 'ERR Not enough free space on the server.')


class TimeLimits(ServerTest):
    '''The real limits are 30 s without data during a transfer and 300 s without a message.
    They are shortened here to 1 s and 3 s so the tests run quickly. A stalled transfer must
    be dropped within STALL_SECONDS, before the idle limit could have done it instead.'''
    STALL_SECONDS = 2

    def setUp(self):
        super().setUp()
        for module, name, seconds in ((fc, 'TRANSFER_TIMEOUT', 1), (server, 'IDLE_TIMEOUT', 3)):
            patcher = mock.patch.object(module, name, seconds)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.name, self.data = unique('keep.txt'), os.urandom(5000)
        self.connect().upload(self.name, self.data)

    def test_no_answer_to_exists(self):
        c = self.connect()
        self.assertEqual(c.command(f'upload {self.name} 5000'), 'EXISTS')  #...and the user never answers
        self.assertTrue(c.closed_by_server())
        self.assertTrue(support.wait_until(lambda: not support.is_claimed(self.name)))
        self.assert_logged('timed out')

    def test_no_go_after_size(self):
        c = self.connect()
        self.assertEqual(c.start_download(self.name), 5000)  #...and GO never comes
        self.assertTrue(c.closed_by_server())
        self.assertTrue(support.wait_until(lambda: not support.is_claimed(self.name)))

    def test_upload_that_stalls_halfway(self):
        c = self.connect()
        self.assertEqual(c.start_upload(self.name, 5000, answer='yes'), 'READY')
        c.sock.sendall(b'x' * 2000)  #...then goes quiet with the connection still open
        self.assertTrue(c.closed_by_server(self.STALL_SECONDS))
        self.assertTrue(support.wait_until(lambda: not os.path.exists(fc.safe_path(self.name) + '.part')))
        self.assertEqual(stored_bytes(self.name), self.data)  #the old copy is untouched

    def test_slow_but_steady_upload_is_not_cut_off(self):
        c, new = self.connect(), os.urandom(5000)
        self.assertEqual(c.start_upload(self.name, len(new), answer='yes'), 'READY')
        for i in range(0, len(new), 1000):  #takes about 3 s in total, but never 1 s without data
            c.sock.sendall(new[i:i + 1000])
            time.sleep(0.6)
        self.assertTrue(c.recv().startswith('OK'))
        self.assertEqual(stored_bytes(self.name), new)

    def test_download_whose_client_stops_reading(self):
        name = unique('lecture.mp4')
        self.connect().upload(name, os.urandom(32 * MB))
        c = self.connect(rcvbuf=4096)
        c.start_download(name)
        c.send('GO')  #...then never reads, so the server's send buffer fills up
        self.assertTrue(support.wait_until(lambda: not support.is_claimed(name), self.STALL_SECONDS + 0.5), fc.in_use)

    def test_idle_client_is_disconnected(self):
        c = self.connect()
        self.assertTrue(c.closed_by_server())
        self.assert_logged('timed out')

    def test_after_a_transfer_the_idle_limit_applies_again(self):
        c = self.connect()
        self.assertTrue(c.upload(unique('tiny.txt'), b'x').startswith('OK'))
        time.sleep(2)  #longer than the transfer limit, shorter than the idle limit
        self.assertTrue(c.command('help').startswith('OK'))


class BrokenTransfers(ServerTest):

    def setUp(self):
        super().setUp()
        self.name, self.data = unique('keep.txt'), os.urandom(5000)
        self.connect().upload(self.name, self.data)

    def test_disk_error_in_the_middle_of_an_upload_closes_the_connection(self):
        def disk_fills_up(connection, path, size):
            with open(path, 'wb') as f:
                f.write(recv_exact(connection, 1000))
            raise OSError(28, 'No space left on device')

        with mock.patch.object(fc, 'receive_file', disk_fills_up):
            c = self.connect()
            self.assertEqual(c.start_upload(self.name, 5000, answer='yes'), 'READY')
            c.sock.sendall(os.urandom(5000))
            self.assertTrue(c.closed_by_server())
        self.assertNotIn('Unknown command', self.server_log())  #file bytes were never read as commands
        self.assertEqual(stored_bytes(self.name), self.data)
        self.assertFalse(os.path.exists(fc.safe_path(self.name) + '.part'))

    def test_client_vanishes_in_the_middle_of_an_upload(self):
        c = self.connect()
        self.assertEqual(c.start_upload(self.name, 5000, answer='yes'), 'READY')
        c.sock.sendall(b'x' * 2000)
        c.close()
        self.assertTrue(support.wait_until(lambda: not support.is_claimed(self.name)))
        self.assertFalse(os.path.exists(fc.safe_path(self.name) + '.part'))
        self.assertEqual(self.connect().download(self.name)[1], sha(self.data))

    def test_client_vanishes_in_the_middle_of_a_download(self):
        name, data = unique('lecture.mp4'), os.urandom(16 * MB)
        self.connect().upload(name, data)
        c = self.connect()
        c.start_download(name)
        c.send('GO')
        c.sock.recv(65536)
        c.close()
        self.assertTrue(support.wait_until(lambda: not support.is_claimed(name), 10))
        self.assertEqual(self.connect().download(name), (f'OK {name} downloaded.', sha(data)))

    def test_failed_first_upload_leaves_no_trace(self):
        name, c = unique('new.txt'), self.connect()
        self.assertEqual(c.start_upload(name, 5000), 'READY')
        c.sock.sendall(b'x' * 100)
        c.close()
        self.assertTrue(support.wait_until(lambda: not support.is_claimed(name)))
        self.assertNotIn(name, fc.registry['files'])
        self.assertNotIn(name, self.connect().command('dir'))
        self.assertFalse(os.path.exists(fc.safe_path(name) + '.part'))


class BadMessages(ServerTest):
    '''Whatever one client sends, only its own connection is affected.'''

    def assert_only_that_connection_closes(self, raw_bytes, tls=True):
        bad, good = self.connect(tls=tls, login=tls), self.connect()
        bad.sock.sendall(raw_bytes)
        self.assertTrue(bad.closed_by_server())
        self.assertTrue(good.command('help').startswith('OK'))

    def test_text_that_is_not_utf8(self):
        self.assert_only_that_connection_closes(HEADER.pack(2) + b'\xff\xfe')
        self.assert_logged('sent a bad message')

    def test_length_over_the_limit(self):
        self.assert_only_that_connection_closes(HEADER.pack(MAX_MESSAGE_SIZE + 1))

    def test_a_web_browser_connecting_by_mistake(self):
        self.assert_only_that_connection_closes(b'GET / HTTP/1.1\r\nHost: example\r\n\r\n', tls=False)
        self.assert_logged('TLS handshake failed')

    def test_client_closing_in_the_middle_of_a_message(self):
        bad, good = self.connect(), self.connect()
        bad.sock.sendall(HEADER.pack(10) + b'abc')
        bad.close()
        self.assertTrue(good.command('help').startswith('OK'))


class Registry(ServerTest):

    def test_saved_without_a_temp_file_left_behind(self):
        self.connect().upload(unique('saved.txt'), b'x')
        self.assertFalse(os.path.exists(fc.REGISTRY_FILE + '.tmp'))
        with open(fc.REGISTRY_FILE) as f, fc.registry_lock:
            self.assertEqual(json.load(f), fc.registry)

    def test_a_restarted_server_remembers_its_files_and_cleans_up(self):
        name = unique('survivor.txt')
        self.connect().upload(name, b'still here')
        leftover = os.path.join(support.STORAGE, 'interrupted.mov.part')
        with open(leftover, 'wb') as f:
            f.write(b'half')
        #a second Python process loads file_commands from scratch, like the server does after a restart
        loaded = subprocess.run(
            [sys.executable, '-c', 'import json, file_commands as fc; print(json.dumps(fc.registry))'],
            cwd=support.REPO, env=dict(os.environ, CNT_DATA_DIR=support.DATA_DIR),
            capture_output=True, text=True, timeout=30, check=True)
        restarted = json.loads(loaded.stdout)
        self.assertEqual(restarted['files'][name], fc.registry['files'][name])
        self.assertEqual(restarted['counters'], fc.registry['counters'])
        self.assertFalse(os.path.exists(leftover))


class KnownBugs(ServerTest):
    '''Bugs listed in TESTING.md that are not fixed yet. Each one is expected to fail. When a
    fix lands, unittest reports an "unexpected success": delete the @expectedFailure line then.'''

    @unittest.expectedFailure
    def test_b1_folder_named_like_the_next_id_breaks_uploads(self):
        c = self.connect()
        next_id = f"txt{fc.registry['counters']['txt'] + 1:03d}"
        c.command(f'subfolder create {next_id}')
        self.addCleanup(shutil.rmtree, os.path.join(support.STORAGE, next_id), True)
        name = unique('victim.txt')
        try:
            reply = c.upload(name, b'hello')
        except OSError:
            reply = None
        self.assertIsNotNone(reply, 'the server closed the connection instead of replying')
        listed = name in self.connect().command('dir')
        downloadable = self.connect().download(name)[0].startswith('OK')
        self.assertEqual(listed, downloadable, 'dir lists a file that cannot be downloaded')


if __name__ == '__main__':
    unittest.main()
