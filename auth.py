"""Manage the server's password records. Run `python auth.py <username>` to add a user."""

import argparse
from contextlib import closing
from getpass import getpass
import hashlib
import hmac
import os
from pathlib import Path
import sqlite3

from protocol import valid_username

PBKDF2_ITERATIONS = 600_000
MAX_PASSWORD_BYTES = 1024
DEFAULT_USERS_DB = Path(__file__).resolve().parent / 'secrets' / 'users.db'


def users_db_path():
    return Path(os.environ.get('CNT_USERS_DB') or DEFAULT_USERS_DB)


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password, salt, PBKDF2_ITERATIONS)


def add_user(path, username, password):
    if not valid_username(username):
        raise ValueError('Use 1 to 64 non-whitespace characters for the username.')
    password_bytes = password.encode('utf-8')
    if not 1 <= len(password_bytes) <= MAX_PASSWORD_BYTES:
        raise ValueError(f'Password must be 1 to {MAX_PASSWORD_BYTES} UTF-8 bytes.')

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    salt = os.urandom(16)
    digest = password_hash(password_bytes, salt)
    with closing(sqlite3.connect(path)) as database, database:
        database.execute(
            'CREATE TABLE IF NOT EXISTS users ('
            'username TEXT PRIMARY KEY, salt BLOB NOT NULL, digest BLOB NOT NULL)'
        )
        try:
            database.execute('INSERT INTO users VALUES (?, ?, ?)', (username, salt, digest))
        except sqlite3.IntegrityError:
            raise ValueError('That username already exists.') from None


def load_users(path):
    """Read the credential records once at server startup."""
    uri = f'{path.resolve().as_uri()}?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as database:
        users = {
            username: (salt, digest)
            for username, salt, digest in database.execute('SELECT username, salt, digest FROM users')
        }
    if not users:
        raise ValueError('The user database is empty.')
    return users


def verify_password(users, username, password):
    password_bytes = password.encode('utf-8')
    if not valid_username(username) or not 1 <= len(password_bytes) <= MAX_PASSWORD_BYTES:
        return False
    # Do the same work for known and unknown usernames.
    record = users.get(username)
    salt, expected = record if record is not None else (bytes(16), bytes(32))
    matches = hmac.compare_digest(password_hash(password_bytes, salt), expected)
    return record is not None and matches


def main():
    parser = argparse.ArgumentParser(description='Add a file server user.')
    parser.add_argument('username')
    args = parser.parse_args()
    try:
        password = getpass('Password: ')
        if password != getpass('Confirm password: '):
            raise ValueError('Passwords do not match.')
        add_user(users_db_path(), args.username, password)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Added user {args.username!r}.')


if __name__ == '__main__':
    main()
