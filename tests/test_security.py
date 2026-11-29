#tests/test_security.py
#Login checks that tests/test_client.py doesn't already cover. That file checks certificate
#trust, hostname checks, plain TCP being refused, commands before login and the 3-try limit.

import unittest
from unittest import mock

from tests import support
from tests.support import ServerTest, server


class Login(ServerTest):

    def test_unknown_user_and_wrong_password_get_the_same_reply(self):
        '''so nobody can find out which usernames exist (S5 in TESTING.md)'''
        c = self.connect(login=False)
        unknown_user = c.command('login nobody some password')
        wrong_password = c.command(f'login {support.USERNAME} some password')
        self.assertEqual(unknown_user, 'ERR Invalid username or password.')
        self.assertEqual(wrong_password, unknown_user)

    def test_passwords_never_appear_in_the_server_log(self):
        '''S6 in TESTING.md'''
        wrong = 'Wr0ng-but-memorable'
        self.connect(login=False).command(f'login {support.USERNAME} {wrong}')
        c = self.connect()
        c.command('dir')
        c.close()
        support.wait_until(lambda: not server.clients)
        log = self.server_log()
        self.assertIn('connected', log)  #the log did capture these sessions
        self.assertNotIn(support.PASSWORD, log)
        self.assertNotIn(wrong, log)

    def test_logging_in_twice_is_refused(self):
        self.assertEqual(self.connect().command(f'login {support.USERNAME} {support.PASSWORD}'),
                         'ERR Already logged in.')

    def test_a_client_that_never_logs_in_is_disconnected(self):
        with mock.patch.object(server, 'LOGIN_TIMEOUT', 1):  #30 s on the real server
            c = self.connect(login=False)
            self.assertTrue(c.closed_by_server(4))
        self.assertTrue(self.connect().command('help').startswith('OK'))  #others can still log in


if __name__ == '__main__':
    unittest.main()
