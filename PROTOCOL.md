# Client-Server Protocol

This is how `client.py` and `server.py` talk to each other. Build against this document and reuse the helpers in `protocol.py` instead of calling `recv()` directly for text messages.

## Message format

TCP is a stream of bytes, so a single `recv()` can return half a message or two messages stuck together. To keep them apart, every text message is sent as:

```text
[4-byte big-endian length][UTF-8 text]
```

| Helper | What it does |
|---|---|
| `send_msg(sock, text)` | Sends one text message |
| `recv_msg(sock)` | Returns the next text message, or `None` if the other side closed the connection cleanly |
| `recv_exact(sock, size)` | Reads exactly `size` bytes. For small reads only |

Text messages are limited to 1 MB. If either side breaks the format, the helpers raise `ProtocolError`, and the server closes that connection.

**File contents are the exception.** They are sent as raw bytes with no length prefix, only at the points shown below, and only after both sides know the exact size. Read and write them in chunks of about 64 KB. Never load a whole file into memory, because files can be 2 GB.

## Replies

Every command ends with exactly one final reply, which starts with `OK` or `ERR`:

```text
OK notes.txt uploaded.
ERR notes.txt does not exist on the server.
```

Split it with `status, _, text = reply.partition(' ')`, then show `text` to the user. Replies can span several lines, as `dir` does.

`EXISTS`, `READY` and `SIZE <n>` are in-progress steps, not final replies. Always keep reading until you receive the final `OK` or `ERR`, or the next command's reply will be out of step.

## Conversations

`C:` is the client and `S:` is the server. Each line is one text message unless it says raw bytes.

### Upload

The client adds the file size as the last word of the command. The user only types `upload <filename>`.

```text
C: upload notes.txt 1048576
S: READY                      or ERR <reason>, which ends the command
C: <1048576 raw bytes>
S: OK notes.txt uploaded.     or ERR <reason>
```

If the file already exists, the server asks first:

```text
C: upload notes.txt 1048576
S: EXISTS
C: yes                        (ask the user; anything except yes or y cancels)
S: READY                      or ERR Upload cancelled.
C: <1048576 raw bytes>
S: OK notes.txt uploaded.     or ERR <reason>
```

### Download

```text
C: download notes.txt
S: SIZE 1048576               or ERR <reason>, which ends the command
C: GO                         (or CANCEL, and the server replies ERR Download cancelled.)
S: <1048576 raw bytes>
S: OK notes.txt downloaded.   or ERR <reason>
```

Read exactly the number of bytes given by `SIZE`, then read the final reply as a normal text message.

### Everything else

Each of these is one message from the client and one final reply from the server:

```text
C: delete notes.txt
C: dir
C: subfolder create photos
C: subfolder delete photos
C: help
```

`connect` and `quit` are handled by the client. To quit, close the socket.

File names can contain spaces. Paths inside the server storage use forward slashes, for example `photos/cat.png`. Subfolder names can't contain spaces.

## When things go wrong

What the client should expect, and show the user:

- **Files in use.** Several clients can download the same file at once. Uploading or deleting a file while anyone is uploading or downloading it gets `ERR <name> is being used right now...`, and the user can try again later.
- **Not enough space.** An upload that wouldn't fit gets `ERR Not enough free space on the server.` instead of `READY`, so no file bytes are sent. The server always keeps 100 MB of its disk free.
- **File types.** Only the extensions listed in `TYPES` in `file_commands.py` are accepted. Anything else gets `ERR Only text, audio and video files are supported.`
- **Time limits.** The server closes the connection when the client goes quiet for too long:
  - 10 seconds to finish the TLS handshake
  - 30 seconds for each login message
  - 5 minutes between commands, which also covers answering `EXISTS` or `SIZE`
  - 30 seconds without any data while file bytes are moving

  When the next send or receive fails because of this, tell the user they were disconnected and let them reconnect.
- **Transfers that break halfway.** Once raw file bytes have started moving, the server can't send an `ERR` in the middle, because the client couldn't tell it apart from file data. So it closes the connection instead. The client sees a send that fails with a connection error, or a receive that returns no data before the promised size. Tell the user the transfer failed and let them reconnect. A failed upload never replaces the old copy of the file on the server.

## TLS and login

All messages and file bytes travel over TLS 1.2 or later. The server loads its
certificate and key from `CNT_TLS_CERT` and `CNT_TLS_KEY`. The client trusts
the CA in `CNT_TLS_CA` and verifies the server certificate against the
hostname or IP used to connect before sending credentials.

Each server worker allows 10 seconds for the handshake. A failed or stalled
handshake closes that connection before the server reads a protocol message.
There is no plaintext fallback or framed `ERR` reply for a TLS failure. The
listener continues accepting connections while workers handle handshakes.
See the README for certificate setup and connection errors.

The first application message is a login request. The server begins accepting
file commands only after checking the password and sending an `OK` reply.

```text
C: login <username> <password>
S: OK <text>                  or ERR <reason>
```

Usernames are case-sensitive and contain 1 to 64 printable characters without
whitespace. The password is the rest of the message after the separator
following the username and can contain spaces. The server replies
`ERR Login required.` to commands sent before login and closes after three
rejections. The bundled client closes the session on any login error and
prompts for credentials again on the next `connect`.
