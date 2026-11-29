#tests/test_large_files.py
#The file sizes the project asks for: 25 MB text, 0.5 GB audio and 2 GB video, each uploaded
#and downloaded with a SHA-256 check and the server's memory watched.
#The 25 MB test always runs. The big two take about a minute, so they only run when asked:
#   Windows PowerShell:  $env:CNT_BIG_TESTS = '1'; python -m unittest tests.test_large_files -v
#   Linux (the VM):      CNT_BIG_TESTS=1 python -m unittest tests.test_large_files -v

import hashlib
import os
import shutil
import time
import unittest

from tests import support
from tests.support import MB, ServerTest, fc, file_sha, generated_blocks, peak_memory_mb, stored_path, unique

BIG_TESTS = os.environ.get('CNT_BIG_TESTS') == '1'
MEMORY_LIMIT_MB = 100  #the server streams in 64 KB chunks, so memory must not grow with file size


class LargeFiles(ServerTest):

    def round_trip(self, name, size):
        needed = size + fc.MIN_FREE_SPACE + 100 * MB
        if shutil.disk_usage(support.DATA_DIR).free < needed:
            self.skipTest(f'needs {needed // MB} MB free in {support.DATA_DIR}')
        c = self.connect(timeout=120)
        memory_before = peak_memory_mb()

        started = time.time()
        self.assertEqual(c.start_upload(name, size), 'READY')
        sent = hashlib.sha256()
        for block in generated_blocks(size):
            sent.update(block)
            c.sock.sendall(block)
        reply = c.recv()
        upload_seconds = time.time() - started
        self.assertTrue(reply.startswith(f'OK {name} uploaded as'), reply)
        self.assertEqual(file_sha(stored_path(name)), sent.hexdigest(), 'file on disk differs from what was sent')

        started = time.time()
        self.assertEqual(c.download(name), (f'OK {name} downloaded.', sent.hexdigest()))
        download_seconds = time.time() - started

        growth = peak_memory_mb() - memory_before
        self.assertLess(growth, MEMORY_LIMIT_MB, f'peak memory grew by {growth:.0f} MB')
        print(f'\n    {size // MB} MB: upload {size / MB / upload_seconds:.0f} MB/s, '
              f'download {size / MB / download_seconds:.0f} MB/s, peak memory +{growth:.0f} MB', end=' ')
        self.assertEqual(c.command(f'delete {name}'), f'OK {name} deleted.')  #frees the disk again

    def test_25_mb_text(self):
        self.round_trip(unique('book.txt'), 25 * MB)

    @unittest.skipUnless(BIG_TESTS, 'set CNT_BIG_TESTS=1 to run')
    def test_half_gb_audio(self):
        self.round_trip(unique('album.wav'), 512 * MB)

    @unittest.skipUnless(BIG_TESTS, 'set CNT_BIG_TESTS=1 to run')
    def test_2_gb_video(self):
        self.round_trip(unique('movie.mp4'), 2048 * MB)


if __name__ == '__main__':
    unittest.main()
