#tests/test_stats.py
#Checks that the server records what analysis.py needs for the report: connections, command
#response times and transfers with their sizes and times. Skipped while analysis.py has no
#collector (before main's analysis.py is merged into this branch).

import os
import time
import unittest

from tests import support
from tests.support import ServerTest, unique

try:
    from analysis import Collector, collector, summarize
except ImportError:
    collector = None


@unittest.skipIf(collector is None, 'analysis.py has no collector on this branch yet')
class StatsRecording(ServerTest):

    def setUp(self):
        super().setUp()
        with collector._lock:
            self._first_event = len(collector.events)

    def events(self, client=None, kind=None):
        '''events recorded since this test started, optionally for one client or of one kind'''
        with collector._lock:
            events = list(collector.events[self._first_event:])
        return [e for e in events
                if (client is None or e['client'] == client) and (kind is None or e['kind'] == kind)]

    @staticmethod
    def name_of(c):
        '''the name the server uses for this client in its events, e.g. 127.0.0.1:52811'''
        host, port = c.sock.getsockname()
        return f'{host}:{port}'

    def test_events_go_to_the_file_set_by_analysis_stats_file(self):
        self.connect().command('help')
        self.assertEqual(collector.stats_file, support.STATS_FILE)
        self.assertTrue(support.wait_until(lambda: os.path.exists(support.STATS_FILE)))

    def test_connect_command_and_disconnect_are_recorded(self):
        c = self.connect()
        me = self.name_of(c)
        c.command('help')
        c.close()
        self.assertTrue(support.wait_until(lambda: self.events(me, 'disconnect')))
        self.assertEqual([e['kind'] for e in self.events(me)], ['connect', 'command', 'disconnect'])
        command = self.events(me, 'command')[0]
        self.assertEqual(command['details'], 'help')
        self.assertTrue(command['success'])
        self.assertGreaterEqual(command['duration_ms'], 0)

    def test_a_failed_command_is_marked_unsuccessful(self):
        c = self.connect()
        c.command('download ghost.txt')
        self.assertFalse(self.events(self.name_of(c), 'command')[0]['success'])

    def test_upload_download_and_delete_record_size_and_time(self):
        c, name, data = self.connect(), unique('measured.mp3'), os.urandom(support.MB)
        me = self.name_of(c)
        c.upload(name, data)
        c.download(name)
        c.command(f'delete {name}')
        for kind in ('upload', 'download', 'delete'):
            with self.subTest(kind=kind):
                [event] = self.events(me, kind)
                self.assertEqual((event['size_bytes'], event['success'], event['details']), (len(data), True, name))
                self.assertGreater(event['duration_ms'], 0)
        summary = summarize(self.events(me))
        self.assertEqual((summary['uploads']['ok_count'], summary['downloads']['ok_count']), (1, 1))
        self.assertGreater(summary['uploads']['rate_mb_s_avg'], 0)

    def test_cancelled_upload_is_recorded_as_failed(self):
        c, name = self.connect(), unique('kept.txt')
        c.upload(name, b'first')
        c.upload(name, b'second', answer='no')
        self.assertEqual([e['success'] for e in self.events(self.name_of(c), 'upload')], [True, False])

    @unittest.expectedFailure
    def test_b2_upload_time_does_not_include_the_overwrite_question(self):
        '''Bug B2 in TESTING.md: the upload timer starts before EXISTS, so the seconds the user
        spends answering yes/no count as transfer time and make MB/s look slower.'''
        c, name = self.connect(), unique('thinking.txt')
        c.upload(name, b'first')
        self.assertEqual(c.command(f'upload {name} 1000'), 'EXISTS')
        time.sleep(1)  #the user thinks for a second
        self.assertEqual(c.command('yes'), 'READY')
        c.sock.sendall(bytes(1000))
        c.recv()
        overwrite = self.events(self.name_of(c), 'upload')[-1]
        self.assertLess(overwrite['duration_ms'], 500, 'sending 1000 bytes on localhost took over half a second')

    @unittest.expectedFailure
    def test_b3_stats_from_before_a_restart_are_kept(self):
        '''Bug B3 in TESTING.md: a new Collector starts with no events and its first save
        replaces the file, so restarting the server erases the earlier measurements.'''
        path = os.path.join(support.DATA_DIR, unique('restart_stats.json'))
        before_restart = Collector(path)
        for kind in ('connect', 'upload', 'disconnect'):
            before_restart.record(kind, client='a')
        after_restart = Collector(path)  #what the server creates when it starts again
        after_restart.record('connect', client='b')
        self.assertEqual(len(Collector(path).load()), 4)


if __name__ == '__main__':
    unittest.main()
