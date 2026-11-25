#tests/test_commands.py
#Every server command, one client at a time: the expected reply for normal use and for mistakes.

import json
import os
import re
import unittest

from tests import support
from tests.support import ServerTest, fc, sha, stored_bytes, stored_path, unique


class Help(ServerTest):

    def test_help_lists_the_commands(self):
        reply = self.connect().command('help')
        self.assertTrue(reply.startswith('OK Server commands'), reply)
        for command in ('upload', 'download', 'delete', 'dir', 'subfolder'):
            self.assertIn(command, reply)

    def test_commands_are_not_case_sensitive(self):
        self.assertTrue(self.connect().command('HELP').startswith('OK Server commands'))

    def test_unknown_command(self):
        self.assertEqual(self.connect().command('fly away'),
                         'ERR Unknown command "fly". Type help to see the commands.')

    def test_blank_message(self):
        self.assertEqual(self.connect().command('   '), 'ERR No command received')

    def test_many_commands_on_one_connection_stay_in_step(self):
        c = self.connect()
        for _ in range(50):
            self.assertTrue(c.command('help').startswith('OK'))
            self.assertTrue(c.command('dir').startswith('OK'))


class Upload(ServerTest):

    def test_new_file_is_stored_under_its_id(self):
        name, data = unique('notes.txt'), os.urandom(10_000)
        reply = self.connect().upload(name, data)
        self.assertRegex(reply, rf'^OK {re.escape(name)} uploaded as txt\d{{3}}\.$')
        self.assertEqual(stored_bytes(name), data)

    def test_each_type_gets_its_prefix(self):
        c = self.connect()
        for ext, prefix in (('.txt', 'txt'), ('.pdf', 'txt'), ('.docx', 'txt'), ('.mp3', 'aud'),
                            ('.wav', 'aud'), ('.mp4', 'vid'), ('.mov', 'vid'), ('.MP3', 'aud')):
            with self.subTest(ext=ext):
                reply = c.upload(unique('file' + ext), b'data')
                self.assertRegex(reply, rf' uploaded as {prefix}\d{{3}}\.$')

    def test_unsupported_types_are_refused(self):
        c = self.connect()
        for name in ('setup.exe', 'photo.png', 'README'):
            with self.subTest(name=name):
                self.assertEqual(c.command(f'upload {name} 10'), 'ERR Only text, audio and video files are supported.')

    def test_missing_size(self):
        self.assertEqual(self.connect().command('upload notes.txt'), 'ERR Usage: upload <filename>')

    def test_empty_file(self):
        c, name = self.connect(), unique('empty.txt')
        self.assertTrue(c.upload(name, b'').startswith('OK'))
        self.assertEqual(c.download(name), (f'OK {name} downloaded.', sha(b'')))

    def test_name_with_spaces(self):
        c, name, data = self.connect(), unique('my lecture notes.txt'), os.urandom(5000)
        self.assertTrue(c.upload(name, data).startswith(f'OK {name} uploaded as txt'))
        self.assertEqual(c.download(name), (f'OK {name} downloaded.', sha(data)))

    def test_overwrite_yes_replaces_the_file_and_keeps_its_id(self):
        c, name = self.connect(), unique('report.pdf')
        first = c.upload(name, b'version 1')
        second = c.upload(name, b'version 2', answer='yes')
        self.assertEqual(first.split()[-1], second.split()[-1])  #same ID, e.g. txt007.
        self.assertEqual(stored_bytes(name), b'version 2')

    def test_overwrite_y_also_means_yes(self):
        c, name = self.connect(), unique('report.txt')
        c.upload(name, b'version 1')
        self.assertTrue(c.upload(name, b'version 2', answer='Y').startswith('OK'))
        self.assertEqual(stored_bytes(name), b'version 2')

    def test_overwrite_no_keeps_the_old_file(self):
        c, name = self.connect(), unique('report.txt')
        c.upload(name, b'version 1')
        for answer in ('no', 'n', 'maybe', ''):
            with self.subTest(answer=answer):
                self.assertEqual(c.upload(name, b'version 2', answer=answer), 'ERR Upload cancelled.')
                self.assertEqual(stored_bytes(name), b'version 1')
        self.assertTrue(c.command('help').startswith('OK'))  #still in step after cancelling

    def test_paths_outside_the_storage_folder_are_refused(self):
        c = self.connect()
        outside = os.path.abspath(os.sep + 'escape.txt').replace('\\', '/')
        for name in ('../escape.txt', '../../escape.txt', 'old/../../escape.txt', outside):
            with self.subTest(name=name):
                self.assertEqual(c.command(f'upload {name} 5'), 'ERR That file name is not allowed.')
        self.assertFalse(os.path.exists(os.path.join(support.DATA_DIR, 'escape.txt')))

    def test_folder_that_does_not_exist(self):
        self.assertEqual(self.connect().command('upload nofolder/a.txt 5'),
                         'ERR That folder does not exist on the server.')

    def test_name_of_an_existing_folder(self):
        c, folder = self.connect(), unique('folder')
        c.command(f'subfolder create {folder}')
        self.assertEqual(c.command(f'upload {folder} 5'), f'ERR {folder} is a folder, not a file.')

    def test_registry_file_remembers_the_name(self):
        name = unique('saved.txt')
        reply = self.connect().upload(name, b'x')
        with open(fc.REGISTRY_FILE) as f:
            self.assertEqual(json.load(f)['files'][name] + '.', reply.split()[-1])


class Download(ServerTest):

    def test_download_returns_exactly_the_uploaded_bytes(self):
        c, name, data = self.connect(), unique('song.mp3'), os.urandom(3 * support.MB + 123)
        c.upload(name, data)
        self.assertEqual(c.command(f'download {name}'), f'SIZE {len(data)}')
        self.assertEqual(c.finish_download(len(data)), (f'OK {name} downloaded.', sha(data)))

    def test_cancel_after_size(self):
        c, name = self.connect(), unique('song.mp3')
        c.upload(name, b'abc')
        self.assertEqual(c.start_download(name), 3)
        self.assertEqual(c.command('CANCEL'), 'ERR Download cancelled.')
        self.assertTrue(c.command('help').startswith('OK'))  #still in step after cancelling

    def test_file_that_does_not_exist(self):
        self.assertEqual(self.connect().command('download ghost.txt'), 'ERR ghost.txt does not exist on the server.')

    def test_missing_name(self):
        self.assertEqual(self.connect().command('download'), 'ERR Usage: download <filename>')

    def test_file_inside_a_subfolder(self):
        c, folder, data = self.connect(), unique('docs'), os.urandom(2000)
        c.command(f'subfolder create {folder}')
        self.assertTrue(c.upload(f'{folder}/a.txt', data).startswith('OK'))
        self.assertEqual(c.download(f'{folder}/a.txt'), (f'OK {folder}/a.txt downloaded.', sha(data)))


class Delete(ServerTest):

    def test_delete_removes_the_file_everywhere(self):
        c, name = self.connect(), unique('old.txt')
        c.upload(name, b'bye')
        on_disk = stored_path(name)
        self.assertEqual(c.command(f'delete {name}'), f'OK {name} deleted.')
        self.assertFalse(os.path.exists(on_disk))
        self.assertNotIn(name, c.command('dir'))
        self.assertEqual(c.command(f'download {name}'), f'ERR {name} does not exist on the server.')

    def test_file_that_does_not_exist(self):
        self.assertEqual(self.connect().command('delete ghost.txt'), 'ERR ghost.txt does not exist.')

    def test_missing_name(self):
        self.assertEqual(self.connect().command('delete'), 'ERR Usage: delete <filename>')

    def test_a_deleted_number_is_never_reused(self):
        c, a, b = self.connect(), unique('a.mov'), unique('b.mov')
        c.upload(a, b'1')
        first = fc.registry['files'][a]  #e.g. vid004
        c.command(f'delete {a}')
        c.upload(b, b'2')
        second = fc.registry['files'][b]
        self.assertGreater(int(second[3:]), int(first[3:]))


class Dir(ServerTest):

    def test_lists_files_by_name_with_id_and_folders_with_a_slash(self):
        c, name, folder = self.connect(), unique('listed.wav'), unique('music')
        stored_id = c.upload(name, b'x').split()[-1].rstrip('.')
        c.command(f'subfolder create {folder}')
        reply = c.command('dir')
        self.assertTrue(reply.startswith('OK'))
        self.assertIn(f'{name} ({stored_id})', reply)
        self.assertIn(f'{folder}/', reply)


class Subfolder(ServerTest):

    def test_create_then_delete_an_empty_folder(self):
        c, folder = self.connect(), unique('photos')
        self.assertEqual(c.command(f'subfolder create {folder}'), f'OK Folder {folder} created.')
        self.assertTrue(os.path.isdir(os.path.join(support.STORAGE, folder)))
        self.assertEqual(c.command(f'subfolder delete {folder}'), f'OK Folder {folder} deleted.')
        self.assertFalse(os.path.exists(os.path.join(support.STORAGE, folder)))

    def test_create_a_folder_that_already_exists(self):
        c, folder = self.connect(), unique('photos')
        c.command(f'subfolder create {folder}')
        self.assertEqual(c.command(f'subfolder create {folder}'), f'ERR Folder {folder} already exists.')

    def test_delete_a_folder_that_does_not_exist(self):
        self.assertEqual(self.connect().command('subfolder delete nowhere'), 'ERR Folder nowhere does not exist.')

    def test_a_folder_with_files_is_not_deleted(self):
        c, folder = self.connect(), unique('full')
        c.command(f'subfolder create {folder}')
        c.upload(f'{folder}/a.txt', b'keep me')
        self.assertEqual(c.command(f'subfolder delete {folder}'), f'ERR Folder {folder} is not empty, so it was not deleted.')
        self.assertEqual(c.download(f'{folder}/a.txt')[1], sha(b'keep me'))

    def test_delete_on_a_file_says_it_is_not_a_folder(self):
        c, name = self.connect(), unique('plain.txt')
        stored_id = c.upload(name, b'x').split()[-1].rstrip('.')
        self.assertEqual(c.command(f'subfolder delete {stored_id}'), f'ERR {stored_id} is not a folder.')

    def test_wrong_usage(self):
        c = self.connect()
        for message in ('subfolder', 'subfolder create', 'subfolder make x', 'subfolder create a b'):
            with self.subTest(message=message):
                self.assertEqual(c.command(message), 'ERR Usage: subfolder create <name>  or  subfolder delete <name>')

    def test_folders_outside_the_storage_folder_are_refused(self):
        c = self.connect()
        for message in ('subfolder create ../escape', 'subfolder delete ..', 'subfolder delete ../server_storage'):
            with self.subTest(message=message):
                self.assertEqual(c.command(message), 'ERR That folder name is not allowed.')
        self.assertFalse(os.path.exists(os.path.join(support.DATA_DIR, 'escape')))
        self.assertTrue(os.path.isdir(support.STORAGE))


if __name__ == '__main__':
    unittest.main()
