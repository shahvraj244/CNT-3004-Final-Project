#tests/test_concurrency.py
#Several clients at once: shared downloads, files in use, and unique IDs under parallel uploads.

import os
import threading
import unittest

from tests import support
from tests.support import MB, ServerTest, fc, server, sha, stored_bytes, unique


def run_together(*jobs):
    '''runs each job in its own thread at the same time and returns their results in order'''
    results = [None] * len(jobs)
    errors = []

    def run(i, job):
        try:
            results[i] = job()
        except Exception as e:  #reported by the test instead of vanishing with the thread
            errors.append(e)

    threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    if errors:
        raise errors[0]
    return results


class SharedDownloads(ServerTest):

    def setUp(self):
        super().setUp()
        self.name, self.data = unique('lecture.mp4'), os.urandom(8 * MB)
        self.connect().upload(self.name, self.data)

    def test_three_clients_download_the_same_file_at_once(self):
        readers = [self.connect() for _ in range(3)]
        sizes = [r.start_download(self.name) for r in readers]  #all three are now holding the file
        self.assertEqual(sizes, [len(self.data)] * 3)
        self.assertEqual(fc.in_use[fc.safe_path(self.name)], 3)
        results = run_together(*(lambda r=r: r.finish_download(len(self.data)) for r in readers))
        self.assertEqual(results, [(f'OK {self.name} downloaded.', sha(self.data))] * 3)

    def test_delete_and_upload_wait_until_downloads_finish(self):
        readers = [self.connect() for _ in range(2)]
        for r in readers:
            r.start_download(self.name)
        other = self.connect()
        self.assertEqual(other.command(f'delete {self.name}'),
                         f'ERR {self.name} is being used right now, so it was not deleted.')
        self.assertEqual(other.command(f'upload {self.name} 10'),
                         f'ERR {self.name} is being used right now. Try again in a moment.')
        for r in readers:
            r.finish_download(len(self.data))
        self.assertTrue(support.wait_until(lambda: not support.is_claimed(self.name)))
        self.assertEqual(other.command(f'delete {self.name}'), f'OK {self.name} deleted.')


class UploadHasTheFileToItself(ServerTest):

    def test_nobody_else_can_use_a_file_while_it_is_uploaded(self):
        name, old, new = unique('notes.txt'), os.urandom(5000), os.urandom(5000)
        self.connect().upload(name, old)
        writer, other = self.connect(), self.connect()
        self.assertEqual(writer.start_upload(name, len(new), answer='yes'), 'READY')
        writer.sock.sendall(new[:1000])  #the upload is now half done
        self.assertEqual(other.command(f'download {name}'), f'ERR {name} is being used right now. Try again in a moment.')
        self.assertEqual(other.command(f'delete {name}'), f'ERR {name} is being used right now, so it was not deleted.')
        self.assertEqual(other.command(f'upload {name} 10'), f'ERR {name} is being used right now. Try again in a moment.')
        writer.sock.sendall(new[1000:])
        self.assertTrue(writer.recv().startswith(f'OK {name} uploaded as'))
        self.assertEqual(other.download(name)[1], sha(new))

    def test_two_clients_uploading_the_same_new_name(self):
        name = unique('race.txt')
        first, second = self.connect(), self.connect()
        self.assertEqual(first.start_upload(name, 3), 'READY')
        self.assertEqual(second.command(f'upload {name} 3'), f'ERR {name} is being used right now. Try again in a moment.')
        first.sock.sendall(b'abc')
        self.assertTrue(first.recv().startswith('OK'))


class SimultaneousUploads(ServerTest):

    def test_three_clients_upload_different_files_at_once(self):
        files = {unique(f'clip{i}.mp4'): os.urandom(8 * MB) for i in range(3)}
        clients = [self.connect() for _ in files]
        replies = run_together(*(lambda c=c, n=n, d=d: c.upload(n, d) for c, (n, d) in zip(clients, files.items())))
        for (name, data), reply in zip(files.items(), replies):
            self.assertTrue(reply.startswith(f'OK {name} uploaded as vid'), reply)
            self.assertEqual(stored_bytes(name), data)

    def test_ten_simultaneous_uploads_all_get_different_ids(self):
        names = [unique('note.txt') for _ in range(10)]
        clients = [self.connect() for _ in names]
        replies = run_together(*(lambda c=c, n=n: c.upload(n, os.urandom(100_000)) for c, n in zip(clients, names)))
        ids = [r.split()[-1] for r in replies]
        self.assertEqual(len(set(ids)), 10, ids)
        self.assertEqual(len({fc.registry['files'][n] for n in names}), 10)


class ConnectionPool(ServerTest):

    def test_pool_counts_clients_in_and_out(self):
        clients = [self.connect() for _ in range(3)]
        for c in clients:
            c.command('help')  #makes sure each one has been registered by the server
        self.assertTrue(support.wait_until(lambda: len(server.clients) == 3), server.clients)
        for c in clients:
            c.close()
        self.assertTrue(support.wait_until(lambda: len(server.clients) == 0), server.clients)


if __name__ == '__main__':
    unittest.main()
