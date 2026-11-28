# CNT3004 – Cloud Server Network Analysis Project

A multithreaded file-sharing system built with Python sockets (TCP). Clients connect to a server hosted on Google Cloud Platform (Compute Engine) to upload, download, delete, and list files. The project also collects network performance statistics.

**Group Members:** Vraj S, Nathan S, David P, Ines A

## Files

| File | Purpose |
|---|---|
| `server.py` | Multithreaded server: handles clients, authentication, file storage |
| `client.py` | Command-line client: connect, upload, download, delete, dir, subfolder |
| `analysis.py` | Collects transfer stats (data rate, transfer time, third metric) |

## Client Commands

- `connect <server IP> <port>`
- `upload <filename>`
- `download <filename>`
- `delete <filename>`
- `dir`
- `subfolder create <path>` / `subfolder delete <path>`

## How to Run

1. Install Python 3.
2. Start the server: `python server.py`
3. In another terminal, start the client: `python client.py`

### Certificates for local testing

Use a private CA to sign the server certificate. The local server certificate
needs `DNS:localhost` and `IP:127.0.0.1` in its Subject Alternative Names,
with `CA:FALSE` and extended key usage `serverAuth`.

In a new Codespace, run these OpenSSL commands from the project directory to
create the files under the Git-ignored `secrets/` directory.

```bash
(
  umask 077
  mkdir -p secrets
  cd secrets || exit
  openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 1825 \
    -subj '/CN=CNT-3004 Development CA' -keyout ca.key -out ca.crt \
    -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
    -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -addext 'subjectKeyIdentifier=hash' &&
  openssl req -new -newkey rsa:3072 -nodes -sha256 -subj '/CN=localhost' \
    -keyout server.key -out server.csr &&
  openssl x509 -req -sha256 -days 365 -in server.csr -CA ca.crt -CAkey ca.key \
    -CAcreateserial -out server.crt -extfile /dev/stdin <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:localhost,IP:127.0.0.1
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EOF
)
```

Distribute `ca.crt` to each client. Keep `ca.key` with the certificate
manager and place `server.crt` and `server.key` on the server.

### Using the client

The client uses Python's standard library and the shared `protocol.py` module.
Run it from the project folder with `python3 client.py`, then enter:

```text
connect 127.0.0.1 3300
dir
subfolder create coursework
upload "my notes.txt" --remote "coursework/my notes.txt"
download "coursework/my notes.txt" --output "downloads/notes-copy.txt"
delete "coursework/my notes.txt"
subfolder delete coursework
disconnect
quit
```

Use the server's reachable IP instead of `127.0.0.1` when it runs on another
machine. `help` works even before connecting. Local paths can be absolute or
relative to the client's working directory; quote paths containing spaces.
Without `--remote`, uploads use the local file's basename. Without `--output`,
downloads go to `downloads/<basename>`. Existing remote uploads and existing
local download destinations require confirmation (only `y`/`yes` accepts).

Transfers stream in 64 KB chunks. Downloads use a unique temporary file beside
the destination and replace the destination only after all bytes and the final
`OK` arrive. Failed transfers remove the temporary file and disconnect when
the protocol may be out of sync. Reconnect with `connect` after a timeout or
disconnect. The client has a 10-second connection timeout and a 30-second
timeout per blocking socket operation, not a 30-second total transfer limit.
The printed MB/s uses client elapsed time including the final server reply;
it is distinct from the server's analysis measurement.

This stage uses the server's current plain TCP protocol. Authentication and
TLS are not implemented yet. Connection setup is centralized in
`FileClient.connect()` for that integration.

### Client verification

```bash
python3 -m unittest discover -s tests -v
```

The tests run the real server session handler on a temporary localhost port,
with storage and statistics in temporary folders. They cover the CLI, file and
folder operations, overwrite acceptance/cancellation, invalid files, local
destination failures, reconnecting, and a 25 MB file downloaded by three client
sessions with SHA-256 verification. Scripted peers check malformed replies,
stalled/disconnected transfers, and preservation of existing local files.
These checks do not replace the team's required 0.5 GB audio / 2 GB video,
cloud performance experiments, or security assessment.

For test automation, import `FileClient` from `client.py`. It exposes
`connect(host, port)`, `command(text)` for simple commands,
`upload(local_file, remote=None)`, `download(remote, output=None)`, and
`disconnect()`. Pass a `confirm(prompt)` callback to choose overwrite answers
and an `output(text)` callback to capture messages. A final server rejection
raises `ServerError` without closing the session; broken exchanges close the
session and raise the original exception. Always disconnect in a `finally`
block when using the class directly.

## Analysis menu (extra credit)

The server starts a small console menu alongside the accept loop:

- `1) Predict transfer time` — asks the LLM to estimate the time for a file
  size / protocol / concurrency, then prints the prediction next to the
  measured data collected from real transfers.
- `2) Show collected statistics summary` — prints the saved stats report.
- `0) Quit server`.

The LLM key is read from the environment only (never committed). Providers
are auto-detected: `ANALYSIS_LLM_API_KEY` (generic, optional
`ANALYSIS_LLM_API_BASE` / `ANALYSIS_LLM_MODEL`), `GEMINI_API_KEY` (or
`GOOGLE_API_KEY`), `DEEPSEEK_API_KEY`, then `OPENAI_API_KEY`. With no key the
prediction falls back to a built-in bandwidth model.

PowerShell example:
`$env:GEMINI_API_KEY = "your-key"` then start the server.

The prediction can also be run without the server: `python analysis.py predict <bytes> <tcp|udp> <concurrency>`.

## Notes

- Passwords and keys are never stored in this repository.
- Large test files (text, audio, video) are not committed to GitHub.
