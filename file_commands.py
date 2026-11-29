#file_commands.py
#Cheks if the command entered by the users are valid and returns the reply text to the server.py file 

import json
import os
import shutil
import threading
import time
from contextlib import contextmanager

from analysis import collector
from protocol import err, ok, recv_msg, send_msg

#everything the server stores lives next to this file, not in whatever folder the server
#was started from. CNT_DATA_DIR can point it somewhere else (the tests use a temp folder)
DATA_DIR = os.path.abspath(os.environ.get('CNT_DATA_DIR', os.path.dirname(os.path.abspath(__file__))))
STORAGE = os.path.join(DATA_DIR, 'server_storage')
REGISTRY_FILE = os.path.join(DATA_DIR, 'server_registry.json')  # remembers original name -> stored ID, survives restarts
CHUNK_SIZE = 65536  #size for a file for upload and download
TRANSFER_TIMEOUT = 30  # seconds of silence allowed while file bytes are moving
MIN_FREE_SPACE = 100 * 1024 * 1024  #an upload must leave at least 100 MB free, so it can't fill the server's disk
os.makedirs(STORAGE, exist_ok=True) #creates the storage directory if it doesn't exist


def remove_partial_uploads():
    '''deletes .part files left behind if the server stopped in the middle of an upload'''
    for root, _, files in os.walk(STORAGE):
        for f in files:
            if f.endswith('.part'):
                os.remove(os.path.join(root, f))

remove_partial_uploads()  #safe at startup: no upload can be running yet

#types of file extensions that are supported by the server, any other file type will be rejected
TYPES = {
    '.txt':  'txt',
    '.pdf':  'txt',
    '.docx': 'txt',
    '.mp3':  'aud',
    '.wav':  'aud',
    '.mp4':  'vid',
    '.mov':  'vid',
}
'''Naming convention to store files on the server: each type has a prefix and a counter, e.g. txt001, aud002, vid003.'''
# counters only go up, so a number is never used twice, even after a delete
registry = {'counters': {'txt': 0, 'aud': 0, 'vid': 0}, 'files': {}}
if os.path.exists(REGISTRY_FILE):
    with open(REGISTRY_FILE) as f:
        registry = json.load(f)
registry_lock = threading.Lock()  # two uploads at once must not get the same number

#files being uploaded/downloaded right now, delete is blocked for these
# value = number of active downloads, or -1 when an upload/delete has the file
in_use = {}
in_use_lock = threading.Lock()  #threads share in_use, so a lock protects it

def save_registry():
    '''writes the registry to disk, caller must hold registry_lock'''
    temp = REGISTRY_FILE + '.tmp'  # write aside first so a crash can't corrupt the registry
    with open(temp, 'w') as f:
        json.dump(registry, f)
    os.replace(temp, REGISTRY_FILE)

def assign_id(name, prefix):
    '''new name gets the next number for its type (txt001, txt002...), an existing name keeps its ID'''
    with registry_lock:
        if name not in registry['files']:
            registry['counters'][prefix] += 1
            registry['files'][name] = f"{prefix}{registry['counters'][prefix]:03d}"
            save_registry()
        return registry['files'][name]

def real_path(path, name):
    '''where the file really is on disk (original name -> stored ID), None if not stored'''
    stored_id = registry['files'].get(name)
    return os.path.join(os.path.dirname(path), stored_id) if stored_id else None

def claim(path, shared=False):
    '''marks a file as in use, returns False if another client already has it
    (shared=True lets several downloads read the same file at once)'''
    with in_use_lock:
        users = in_use.get(path, 0)
        if shared:
            if users < 0:
                return False
            in_use[path] = users + 1
            return True
        if users != 0:
            return False
        in_use[path] = -1
        return True

def release(path):
    '''marks a file as no longer in use'''
    with in_use_lock:
        if in_use.get(path, 0) > 1:
            in_use[path] -= 1  # other downloads are still reading it
        else:
            in_use.pop(path, None)

@contextmanager
def transfer_timeout(connection):
    '''short timeout while file bytes move, so a stalled client can't hold the file forever'''
    previous = connection.gettimeout()
    connection.settimeout(TRANSFER_TIMEOUT)
    try:
        yield
    finally:
        connection.settimeout(previous)

def _record_transfer(kind, client, name, size, start, success):
    '''records an upload/download/delete event for analysis.py'''
    collector.record(kind, client=client, size_bytes=size,
                     duration_s=time.perf_counter() - start,
                     success=success, details=name)


def safe_path(name):
    '''converts a filename to a safe path within the STORAGE directory'''
    full = os.path.abspath(os.path.join(STORAGE, name)) #path to file/folder
    root = os.path.abspath(STORAGE)
    # root + os.sep stops sibling folders like server_storage_evil from slipping through
    if full == root or not full.startswith(root + os.sep):
        raise ValueError(f"Unsafe path: {name}")
    return full

def receive_file(connection, file_path, size):
    '''receives exactly size bytes from the client and writes them to file_path'''
    remaining = size
    with open(file_path, 'wb') as f:
        while remaining > 0:
            # never ask for more than what is left, so we don't read into the next message
            chunk = connection.recv(min(CHUNK_SIZE, remaining))
            if not chunk:
                return False  # client disconnected mid-upload
            f.write(chunk)
            remaining -= len(chunk)
    return True

def do_upload(message, connection, client=None):
    '''upload <name> <size>: asks before overwriting, then receives the file'''
    start = time.perf_counter()
    parts = message.split()
    if len(parts) < 3 or not parts[-1].isdigit():  #user adds the size as the last word
        return err('Usage: upload <filename>')
    name = ' '.join(parts[1:-1])
    size = int(parts[-1])
    try:
        path = safe_path(name)
    except ValueError:
        return err('That file name is not allowed.')
    if not os.path.isdir(os.path.dirname(path)):
        return err('That folder does not exist on the server.')
    if os.path.isdir(path):
        return err(f'{name} is a folder, not a file.')
    prefix = TYPES.get(os.path.splitext(name)[1].lower())  #type of files audio, video, or text
    if prefix is None:
        return err('Only text, audio and video files are supported.')
    if size + MIN_FREE_SPACE > shutil.disk_usage(STORAGE).free:  # refuse before any bytes are sent
        return err('Not enough free space on the server.')
    if not claim(path):
        return err(f'{name} is being used right now. Try again in a moment.')
    temp = path + '.part'
    try:
        if name in registry['files']:  #a file with this name is already stored
            send_msg(connection, 'EXISTS')  #client asks the user yes/no and sends the answer back
            answer = (recv_msg(connection) or '').strip().lower()
            if answer not in ('yes', 'y'):
                _record_transfer('upload', client, name, size, start, success=False)
                return err('Upload cancelled.')
        # restart the timer so it covers only the bytes, not the handshake above
        start = time.perf_counter()
        send_msg(connection, 'READY')  #tells the client to start sending the file bytes
        #save to a temp file first so a failed upload never destroys the old file
        with transfer_timeout(connection):
            received = receive_file(connection, temp, size)
        if not received:
            _record_transfer('upload', client, name, size, start, success=False)
            return err('Upload failed: connection lost.')
        stored_id = assign_id(name, prefix)
        os.replace(temp, os.path.join(os.path.dirname(path), stored_id))  # saved under its ID, e.g. txt001
        _record_transfer('upload', client, name, size, start, success=True)
        return ok(f'{name} uploaded as {stored_id}.')
    finally:
        if os.path.exists(temp):
            os.remove(temp)  # cleans up half-finished uploads
        release(path)

def do_download(message, connection, client=None):
    '''download <name>: sends the size, waits for GO, then sends the file'''
    start = time.perf_counter()
    parts = message.split()
    if len(parts) < 2:
        return err('Usage: download <filename>')
    name = ' '.join(parts[1:])
    try:
        path = safe_path(name)
    except ValueError:
        return err('That file name is not allowed.')
    real = real_path(path, name)
    if real is None or not os.path.isfile(real):
        return err(f'{name} does not exist on the server.')
    size = os.path.getsize(real)
    if not claim(path, shared=True):  # many clients may download the same file together
        return err(f'{name} is being used right now. Try again in a moment.')
    try:
        send_msg(connection, f'SIZE {size}')  # client needs the size
        answer = (recv_msg(connection) or '').strip()
        if answer != 'GO':
            _record_transfer('download', client, name, size, start, success=False)
            return err('Download cancelled.')
        start = time.perf_counter()  # timer covers only the bytes sent to the client
        with open(real, 'rb') as f, transfer_timeout(connection):
            while True:
                chunk = f.read(CHUNK_SIZE)
                if not chunk:
                    break
                connection.sendall(chunk)
        _record_transfer('download', client, name, size, start, success=True)
        return ok(f'{name} downloaded.')
    finally:
        release(path)

def do_delete(message, client=None):
    '''delete <name>: removes a file unless it is missing or in use'''
    start = time.perf_counter()
    parts = message.split()
    if len(parts) < 2:
        return err('Usage: delete <filename>')
    name = ' '.join(parts[1:])
    try:
        path = safe_path(name)
    except ValueError:
        return err('That file name is not allowed.')
    real = real_path(path, name)
    if real is None or not os.path.isfile(real):
        return err(f'{name} does not exist.')
    size = os.path.getsize(real)
    if not claim(path):
        return err(f'{name} is being used right now, so it was not deleted.')
    try:
        os.remove(real)
        with registry_lock:
            del registry['files'][name]  # the counter stays, so this number is never reused
            save_registry()
        collector.record('delete', client=client, size_bytes=size,
                         duration_s=time.perf_counter() - start,
                         success=True, details=name)
        return ok(f'{name} deleted.')
    finally:
        release(path)

def handle_command(message, connection, client=None): #function to check what client's input and return the reply text
    '''checks what client's input and returns the reply text'''
    parts = message.strip().split()
    if not parts:
        return err('No command received')
    command = parts[0].lower() #first word set to command, rest are args

    if command == 'help':
        return ok(
        'Server commands:\n'
        '  upload <file> <size>       send a file to the server\n'
        '  download <file>            fetch a file from the server\n'
        '  delete <file>              remove a stored file\n'
        '  dir                        list files and folders\n'
        '  subfolder create|delete <name>   manage folders\n'
        '  help                       show this message\n'
        'Client commands (type these at your own prompt, not here):\n'
        '  connect                    open the connection\n'
        '  quit                       close the connection and exit'
    )

    if command == 'upload':
        return do_upload(message, connection, client=client)

    if command == 'download':
        return do_download(message, connection, client=client)

    if command == 'delete':
        return do_delete(message, client=client)
    
    if command == 'dir':
        items = []
        for root, dirs, _ in os.walk(STORAGE):
            for d in dirs:
                items.append(os.path.relpath(os.path.join(root, d), STORAGE) + '/')
        with registry_lock:  #files are listed from the registry, so users see their own names
            items += [f'{name} ({stored_id})' for name, stored_id in registry['files'].items()]
        return ok('\n'.join(sorted(items)) if items else 'The server has no files yet.')

    if command == 'subfolder': #function to create or delete subfolders in the server storage directory
        if len(parts) != 3 or parts[1].lower() not in ('create', 'delete'):
            return err('Usage: subfolder create <name>  or  subfolder delete <name>')
        action, name = parts[1].lower(), parts[2]
        try:
            path = safe_path(name)
        except ValueError:
            return err('That folder name is not allowed.')
        try:
            if action == 'create':
                os.makedirs(path)
                return ok(f'Folder {name} created.')
            os.rmdir(path)
            return ok(f'Folder {name} deleted.')
        except FileExistsError:
            return err(f'Folder {name} already exists.')
        except FileNotFoundError:
            return err(f'Folder {name} does not exist.')
        except NotADirectoryError:
            return err(f'{name} is not a folder.')
        except OSError:
            return err(f'Folder {name} is not empty, so it was not deleted.')

    return err(f'Unknown command "{parts[0]}". Type help to see the commands.')