# CNT3004 – Cloud Server Network Analysis Project

A multithreaded file-sharing system built with Python sockets. Clients use
verified TLS and log in before they can upload, download, delete, or list
files on the server hosted on Google Cloud Platform (Compute Engine). The
project also collects network performance statistics.

**Group Members:** Vraj S, Nathan S, David P, Ines A

## Files

| File | Purpose |
|---|---|
| `server.py` | Multithreaded server: handles clients, authentication, file storage |
| `client.py` | Command-line client: connect, upload, download, delete, dir, subfolder |
| `analysis.py` | Collects transfer stats (data rate, transfer time, third metric) |

## Client Commands

- `connect <server host or IP> <port>`
- `upload <filename>`
- `download <filename>`
- `delete <filename>`
- `dir`
- `subfolder create <path>` / `subfolder delete <path>`

## How to Run

1. Install Python 3 and prepare the certificates described below.
2. From the project directory, create a user on the server and start it with
   the TLS certificate and key paths.

   ```bash
   python auth.py alice
   export CNT_TLS_CERT="$PWD/secrets/server.crt"
   export CNT_TLS_KEY="$PWD/secrets/server.key"
   python server.py
   ```

3. In the client terminal, set the trusted CA certificate path and start the client.

   ```bash
   export CNT_TLS_CA="$PWD/secrets/ca.crt"
   python client.py
   ```

The account command prompts for the password and stores a salted hash in
`secrets/users.db`. Set `CNT_USERS_DB` in the server environment to use a
different database path. Restart the server after adding a user.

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

For local testing, enter `connect 127.0.0.1 3300` and supply your username and
password when prompted. Once the client reports a successful connection, the
file commands are available.

```text
dir
subfolder create coursework
upload "my notes.txt" --remote "coursework/my notes.txt"
download "coursework/my notes.txt" --output "downloads/notes-copy.txt"
delete "coursework/my notes.txt"
subfolder delete coursework
disconnect
quit
```

When connecting from another machine, use a reachable hostname or IP listed
in the server certificate's Subject Alternative Names. `help` works even
before connecting. Local paths can be absolute or
relative to the client's working directory; quote paths containing spaces.
Without `--remote`, uploads use the local file's basename. Without `--output`,
downloads go to `downloads/<basename>`. Existing remote uploads and existing
local download destinations require confirmation (only `y`/`yes` accepts).

Transfers stream in 64 KB chunks. Downloads use a unique temporary file beside
the destination and replace the destination only after all bytes and the final
`OK` arrive. Failed transfers remove the temporary file and disconnect when
the protocol may be out of sync. Reconnect with `connect` after a timeout or
disconnect. The client allows up to 10 seconds for the TCP connection and
10 seconds for the TLS handshake, followed by a 30-second timeout per
blocking socket operation.
The printed MB/s uses client elapsed time including the final server reply;
it is distinct from the server's analysis measurement.

### Connection errors

| Symptom | What to check |
|---|---|
| Server exits before listening | Set `CNT_TLS_CERT` and `CNT_TLS_KEY` to readable files for a matching certificate and key. Verify that the user database exists and contains an account. |
| Client reports a missing CA or an untrusted certificate | Set `CNT_TLS_CA` to the readable `ca.crt` for the CA that issued the server certificate. |
| Client reports a hostname or IP mismatch | Use an identity in the server certificate's Subject Alternative Names. |
| TLS handshake fails, times out, or the connection closes before login | Verify the endpoint and use a TLS-capable client. The server closes failed handshakes and continues accepting connections. |
| Client reports invalid username or password | Reconnect with a provisioned account and the correct password. |

### Client verification

```bash
python3 -m unittest discover -s tests -v
```

The tests use the OpenSSL CLI to generate temporary TLS certificates and run
the server on a temporary localhost port with a test account. Storage and
statistics stay in temporary folders. They cover login, the CLI, file and
folder operations, overwrite acceptance/cancellation, invalid files, local
destination failures, reconnecting, and a 25 MB file downloaded by three client
sessions with SHA-256 verification. They also check certificate trust, hostname
verification, plaintext rejection, and connections during or after failed
handshakes. Scripted peers check malformed replies,
stalled/disconnected transfers, and preservation of existing local files.
These checks do not replace the team's required 0.5 GB audio / 2 GB video,
cloud performance experiments, or security assessment.

For test automation, import `FileClient` from `client.py`. It exposes
`connect(host, port, username=..., password=...)`, `command(text)` for simple commands,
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

## Tests

Run `python -m unittest -v` in this folder to run every test, both the server tests and the client tests described above. It takes about a minute and needs the `openssl` command (on Windows it comes with Git). [TESTING.md](TESTING.md) covers the 2 GB tests, the manual and security test plans, and the bugs found so far.

## Notes

- Passwords and keys are never stored in this repository.
- Large test files (text, audio, video) are not committed to GitHub.
