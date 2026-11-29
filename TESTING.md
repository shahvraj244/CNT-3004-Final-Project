# Testing

How we check that the file-sharing system works: automated tests for the server, manual tests through the client, security tests, and the bugs found so far.

## Automated tests

Run from the project folder. You need Python and the `openssl` command. On Windows, `openssl` comes with Git, and the tests find it even when it isn't on your PATH.

You don't need to start `server.py` or create certificates or accounts. The tests make a throwaway certificate and test account, start their own server on a free port, and keep its files in a temporary folder, so `server_storage/`, `secrets/` and the stats file are never touched.

```text
python -m unittest -v
```

`python -m unittest discover -s tests -v` runs the same tests. A full run takes about a minute, and half of that is `tests/test_client.py`. Run it before every pull request. If you change how the server behaves on purpose, update the matching test in the same pull request.

| File | What it checks |
|---|---|
| `tests/test_protocol.py` | Message framing: messages split or stuck together, the 1 MB limit, invalid UTF-8, connections closed mid-message |
| `tests/test_commands.py` | The reply to every command, both for normal use and for mistakes, plus paths that try to leave the storage folder |
| `tests/test_concurrency.py` | 3 clients downloading one file at once, 3 clients uploading at once, "in use" errors, unique IDs when 10 uploads run at once, the connection pool |
| `tests/test_reliability.py` | Startup cleanup, a full disk, time limits, clients that stall or vanish, a disk error mid-upload, bad messages, the registry after a restart |
| `tests/test_large_files.py` | 25 MB, 0.5 GB and 2 GB round trips, checking SHA-256 and the server's memory |
| `tests/test_stats.py` | The events and metrics `analysis.py` records, and that transfer times leave out time spent answering prompts |
| `tests/test_security.py` | Login checks that `test_client.py` doesn't cover: the same reply for unknown users and wrong passwords, no passwords in the server log, logging in twice, clients that never log in |
| `tests/test_client.py` (David) | `client.py` against a real server: every command, overwrite prompts, certificate and hostname checks, plain TCP refused, stalled handshakes, broken transfers |

After every test, the suite also checks that the server let go of every file and connection, and that no client thread crashed.

Logins normally hash the password 600,000 times, which takes about 0.2 seconds each. The server tests log in a few hundred times, so they use a cheaper hash while they run. `test_client.py` starts its own server, which always uses the real one.

**The 0.5 GB and 2 GB tests** take about a minute and need 2.5 GB of free disk space, so they only run when asked:

```text
Windows PowerShell:   $env:CNT_BIG_TESTS = '1'; python -m unittest tests.test_large_files -v
Linux (the VM):       CNT_BIG_TESTS=1 python -m unittest tests.test_large_files -v
```

To see what the server prints during the tests, set `CNT_TEST_LOG=1` in the same way.

**Known bugs** have a test marked `@unittest.expectedFailure`. They show up as "expected failures" and don't fail the run. Once a fix lands, unittest reports an "unexpected success" and the run fails. Delete the `@unittest.expectedFailure` line then.

### Latest results

On 2026-11-29, on Windows over localhost with TLS: everything passed except B5 (Windows only), and the known bugs B1 and B3 failed as expected.

| File | Upload | Download | Server memory | SHA-256 |
|---|---|---|---|---|
| 25 MB text | 199 MB/s | 373 MB/s | +4 MB | Matches |
| 0.5 GB audio | 398 MB/s | 349 MB/s | +0 MB | Matches |
| 2 GB video | 374 MB/s | 513 MB/s | +0 MB | Matches |

These speeds only show that the server code isn't a bottleneck. Real numbers come from the experiments on GCP.

## Manual tests through the client

These can run once `client.py` is ready. Fill in **Actual** and **Pass**, and take a screenshot of each one for the report.

To make test files of the right size with random content, run this, changing the name and the number of MB:

```text
python -c "import os; f = open('movie.mp4', 'wb'); [f.write(os.urandom(1024 * 1024)) for _ in range(2048)]"
```

To compare a file before and after a transfer, use `Get-FileHash movie.mp4` in PowerShell, or `sha256sum movie.mp4` on Linux.

| ID | Steps | Expected | Actual | Pass |
|---|---|---|---|---|
| M1 | Start the server, then the client, run `connect <server IP> 3300` and log in | The client says it is connected. The server prints that the user connected | | |
| M2 | `connect` to a wrong port, or while the server is stopped | A clear error, and the client keeps running | | |
| M3 | `help` | The list of commands | | |
| M4 | `upload notes.txt` (a new file) | `notes.txt uploaded as txt00N.` | | |
| M5 | Upload `notes.txt` again and answer `no` | `Upload cancelled.` The file on the server is unchanged | | |
| M6 | Upload `notes.txt` again and answer `yes` | Uploaded, with the same ID as before | | |
| M7 | `upload setup.exe` | `Only text, audio and video files are supported.` | | |
| M8 | Upload a file that doesn't exist on your computer | An error from the client. Nothing is sent | | |
| M9 | `download notes.txt` and compare SHA-256 | Same SHA-256 as the original | | |
| M10 | `download ghost.txt` | `ghost.txt does not exist on the server.` | | |
| M11 | `dir` | Files with their IDs, for example `notes.txt (txt001)`, and folders ending in `/` | | |
| M12 | `subfolder create photos`, upload `photos/clip.mp4`, then `subfolder delete photos` | `Folder photos is not empty, so it was not deleted.` | | |
| M13 | `delete photos/clip.mp4`, then `subfolder delete photos` | Both succeed | | |
| M14 | `delete notes.txt`, then `dir` | `notes.txt deleted.` It no longer appears in `dir` | | |
| M15 | Upload and download a 25 MB `.txt`, a 0.5 GB `.wav` and a 2 GB `.mp4` | Each finishes, and the SHA-256 matches both ways | | |
| M16 | **The video scenario:** 3 clients each upload or download a large file at the same time | All 3 finish with matching SHA-256. The server shows 3 clients connected | | |
| M17 | Client A downloads a 2 GB file while client B deletes it | B gets `... is being used right now, so it was not deleted.` | | |
| M18 | Close the client window in the middle of a 2 GB upload | The server keeps running. Any older copy still downloads, and the upload can be retried | | |
| M19 | Leave the client idle for more than 5 minutes, then run `dir` | The client says it was disconnected and lets you reconnect | | |
| M20 | Stop the server in the middle of a download | The client says the transfer failed and doesn't hang | | |
| M21 | `quit` | The server prints that the client disconnected | | |

## Security tests

These cover the course rules: no password in clear text, and no keys or passwords in the code or on GitHub. Several are already automated: S3, S4, S7 and S8 in `tests/test_client.py`, S5 and S6 in `tests/test_security.py`, and S11 in `tests/test_commands.py`. Still run them by hand on GCP for the report's screenshots, especially S1 and S2.

| ID | Steps | Expected | Actual | Pass |
|---|---|---|---|---|
| S1 | Record the traffic during login, with Wireshark (filter `tcp.port == 3300`) or `sudo tcpdump -i any -A port 3300` on the VM. Search the recording for the password | Not found. The recording shows a TLS handshake, then only encrypted data | | |
| S2 | Record the traffic while uploading a `.txt` containing a unique phrase | The phrase isn't in the recording | | |
| S3 | Connect and run `dir` before logging in | Refused, with no file names shown | | |
| S4 | Log in with a wrong password 3 times | The connection closes after the third try | | |
| S5 | Log in with an unknown username, then with a real username and a wrong password | The same error both times, so nobody can find out which usernames exist | | |
| S6 | Type the password, then read the server and client output | The password isn't shown on screen or printed anywhere | | |
| S7 | Connect without TLS: `python -c "import socket; s = socket.create_connection(('<server IP>', 3300)); s.sendall(b'\0\0\0\3dir'); print(s.recv(100))"` | No file list. The connection closes | | |
| S8 | Point the client at a server with a different certificate | The client refuses to connect, if it checks the certificate | | |
| S9 | Look at how passwords are stored on the server | No password in plain text, only salted hashes | | |
| S10 | Run `git log --all --name-only --format=` and read the list | No `.pem`, `.key`, `.env`, `users.json`, `secrets/` or API key was ever committed | | |
| S11 | `upload ../escape.txt` and `subfolder create ../escape` | `That file name is not allowed.` and `That folder name is not allowed.` (also covered by the automated tests) | | |

## Bug reports

Copy this for each new bug, and link the fixing commit in **Status** once it's fixed, because the report's "problems faced" section needs commit links.

```text
### B<n>: <what goes wrong, in one line>
- Found:          <date>, on commit <hash>
- Area:           <file or module>
- Steps:          <what to do>
- Expected:       <what should happen>
- Actual:         <what happens>
- Cause:          <why, if known>
- Suggested fix:  <idea>
- Test:           <test name>, marked expectedFailure until fixed
- Status:         open | fixed in <commit link>
```

### B1: A folder named like the next ID breaks uploads of that type

- **Found:** 2026-11-19, on `feature/reliability`
- **Area:** `file_commands.py` (upload and registry) and `server.py`
- **Steps:** on a server with no text files yet, run `subfolder create txt001`, then `upload a.txt`.
- **Expected:** `OK a.txt uploaded as ...`, or a clear `ERR`.
- **Actual:** all the bytes are sent, then the server closes the connection without replying. Afterwards `dir` lists `a.txt (txt001)`, but `download a.txt` says it doesn't exist, and every later upload of `a.txt` fails the same way.
- **Cause:** `assign_id` saves the new name to the registry before the file is moved into place. The move then fails because `txt001` is a folder. `server.py` treats that error like a lost connection and ends the session, even though all the bytes had arrived and an `ERR` could still be sent.
- **Suggested fix:**
  - Move the file into place before saving the registry, and remove the new entry if the move fails.
  - Refuse folder names that look like stored IDs, or keep stored files apart from user folders.
  - In `server.py`, only end the session for errors during the transfer itself.
- **Test:** `test_b1_folder_named_like_the_next_id_breaks_uploads`
- **Status:** open, still present on main at 7337f26

### B2: Transfer times include the time spent answering prompts

- **Found:** 2026-11-23, on main at 49d729a
- **Area:** the stats calls in `file_commands.py`
- **Steps:** upload a file, upload it again, and wait 10 seconds before answering `yes`.
- **Expected:** the recorded upload time covers only the file transfer.
- **Actual:** the recorded upload time includes the 10 seconds, so its MB/s comes out far too low. Downloads have the same problem with the wait for `GO`.
- **Cause:** the timer starts when the command arrives, not when the file bytes start moving.
- **Suggested fix:** start the upload timer after `READY` is sent, and the download timer after `GO` arrives.
- **Test:** `test_transfer_times_leave_out_the_time_spent_answering`
- **Status:** fixed by Nathan in 7cc92ff ("Time only the file bytes when recording transfer duration")

### B3: Restarting the server erases the saved stats

- **Found:** 2026-11-23, on main at 49d729a
- **Area:** `analysis.py`
- **Steps:** run some commands, restart the server, run one command, then run `python analysis.py`.
- **Expected:** the summary includes the events from before the restart. The `analysis.py` docstring says the data survives restarts.
- **Actual:** only events since the restart are left. Measurements taken before a VM or server restart are lost.
- **Cause:** a new `Collector` starts with no events, and its first save replaces the whole file.
- **Suggested fix:** load the existing events when the `Collector` is created, or append each event as one line to a JSON Lines file.
- **Test:** `test_b3_stats_from_before_a_restart_are_kept`
- **Status:** open, still present on main at 7337f26

### B4: The stats file slows every command down as it grows

- **Found:** 2026-11-23, on main at 49d729a
- **Area:** `analysis.py`
- **Steps:** record many events, then time one more `collector.record()` call.
- **Measured:** on a Windows laptop, one more event took about:

  | Events already stored | Time for one more event |
  |---|---|
  | 1,000 | 28 ms |
  | 5,000 | 148 ms |
  | 10,000 | 432 ms |
  | 20,000 | 778 ms |

- **Expected:** recording an event takes about the same time however many are stored.
- **Actual:** every event rewrites the whole file while holding a lock that every client thread shares. Each command records 1 or 2 events, so after a few thousand commands every client waits on the stats file. With 3 clients, the experiments would partly be measuring the stats module rather than the network.
- **Suggested fix:** append one line per event instead of rewriting the file. That would also fix B3.
- **Test:** none, because timings change from machine to machine.
- **Status:** open, still present on main at 7337f26

### B5: A client test hangs on Windows

- **Found:** 2026-11-29, on main at 7337f26
- **Area:** `client.py` and `tests/test_client.py`
- **Steps:** on Windows, run `python -m unittest tests.test_client`.
- **Expected:** all 19 tests pass, as they do on Linux.
- **Actual:** `test_cli_commands_and_confirmation` times out after 15 seconds. The other 18 pass.
- **Cause:** the test pipes the username and password into `client.py`. On Windows, `getpass` reads straight from the keyboard and ignores piped input, so the client waits forever for the password.
- **Suggested fix:** read the password with `input()` when input isn't coming from a terminal (`not sys.stdin.isatty()`), or skip this one test on Windows.
- **Test:** `test_cli_commands_and_confirmation`
- **Status:** open
