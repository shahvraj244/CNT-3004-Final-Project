#tests/test_protocol.py
#Message framing from protocol.py, tested on a connected pair of sockets (no server needed).

import socket
import threading
import time
import unittest

from tests import support  # noqa: F401  (puts the project folder on the import path)
from protocol import HEADER, MAX_MESSAGE_SIZE, ProtocolError, err, ok, recv_msg, send_msg


class Framing(unittest.TestCase):

    def setUp(self):
        self.a, self.b = socket.socketpair()
        self.b.settimeout(5)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)

    def test_text_arrives_exactly_as_sent(self):
        text = 'upload my notes ñ 📄.txt 123\nsecond line'
        send_msg(self.a, text)
        self.assertEqual(recv_msg(self.b), text)

    def test_empty_message(self):
        send_msg(self.a, '')
        self.assertEqual(recv_msg(self.b), '')

    def test_two_messages_sent_together_are_read_separately(self):
        self.a.sendall(b''.join(HEADER.pack(len(t)) + t for t in (b'dir', b'help')))
        self.assertEqual(recv_msg(self.b), 'dir')
        self.assertEqual(recv_msg(self.b), 'help')

    def test_message_arriving_one_byte_at_a_time(self):
        frame = HEADER.pack(5) + b'hello'

        def trickle():
            for byte in frame:
                self.a.sendall(bytes([byte]))
                time.sleep(0.005)

        threading.Thread(target=trickle).start()
        self.assertEqual(recv_msg(self.b), 'hello')

    def test_largest_allowed_message(self):
        text = 'x' * MAX_MESSAGE_SIZE
        sender = threading.Thread(target=send_msg, args=(self.a, text))
        sender.start()
        self.assertEqual(recv_msg(self.b), text)
        sender.join()

    def test_clean_close_between_messages_returns_none(self):
        self.a.close()
        self.assertIsNone(recv_msg(self.b))

    def test_close_in_the_middle_of_the_header(self):
        self.a.sendall(b'\x00\x00')
        self.a.close()
        with self.assertRaises(ConnectionError):
            recv_msg(self.b)

    def test_close_in_the_middle_of_the_text(self):
        self.a.sendall(HEADER.pack(10) + b'abc')
        self.a.close()
        with self.assertRaises(ConnectionError):
            recv_msg(self.b)

    def test_length_over_the_limit_is_refused_before_reading(self):
        self.a.sendall(HEADER.pack(MAX_MESSAGE_SIZE + 1))
        with self.assertRaises(ProtocolError):
            recv_msg(self.b)

    def test_sending_a_message_over_the_limit_is_refused(self):
        with self.assertRaises(ProtocolError):
            send_msg(self.a, 'x' * (MAX_MESSAGE_SIZE + 1))

    def test_text_that_is_not_utf8(self):
        self.a.sendall(HEADER.pack(2) + b'\xff\xfe')
        with self.assertRaises(ProtocolError):
            recv_msg(self.b)


class Replies(unittest.TestCase):

    def test_ok_and_err_prefixes(self):
        self.assertEqual(ok('notes.txt uploaded.'), 'OK notes.txt uploaded.')
        self.assertEqual(err('Upload cancelled.'), 'ERR Upload cancelled.')


if __name__ == '__main__':
    unittest.main()
