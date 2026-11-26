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
