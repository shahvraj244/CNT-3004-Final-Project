#!/usr/bin/env python3
#analysis.py
"""Network statistics for the file-sharing server.

Standalone collector + reporter that starts with the server application
(see server.py, which records events through ``collector``).

Collected per event:
  connect / disconnect   per-client session events
  command                server-side handling time of every client command
  upload / download      transfer events with byte counts and durations
  delete                 delete events

Derived metrics:
  - upload / download data rates in MB/s (MB = 10^6 bytes)
  - file transfer times (avg / median / max)
  - system response times (average command handling time)
  - third metric: peak number of concurrently connected clients

Events are kept in memory and written to ``network_stats.json``
(override with the ``ANALYSIS_STATS_FILE`` environment variable) so the
data survives restarts and can be reviewed offline or fed into the
project report.

Extra credit: ``predict`` asks an LLM (any OpenAI-compatible chat API) to
estimate transfer time from file size, protocol and concurrency. The key is
read from the environment only - never hardcoded or committed. Providers are
auto-detected in this order: ``ANALYSIS_LLM_API_KEY`` (generic, optionally
with ``ANALYSIS_LLM_API_BASE``/``ANALYSIS_LLM_MODEL``), ``GEMINI_API_KEY``
(or ``GOOGLE_API_KEY``), ``DEEPSEEK_API_KEY``, then ``OPENAI_API_KEY``.
Without any key, or if the API call fails, a simple bandwidth model gives a
fallback estimate so the menu option always answers. ``compare`` shows the
AI prediction next to the measured transfer data collected from real
transfers (the extra-credit comparison the brief asks for).
"""

import csv
import json
import os
import re
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request

DEFAULT_STATS_FILE = 'network_stats.json'
DEFAULT_CSV = 'network_stats.csv'
MB = 10**6  # MB/s uses 10^6 bytes so rates are comparable to network specs


class Collector:
    """Thread-safe recorder of network events for the file-sharing server."""

    def __init__(self, stats_file=None):
        self.stats_file = stats_file or os.environ.get('ANALYSIS_STATS_FILE', DEFAULT_STATS_FILE)
        self.events = []
        self._lock = threading.Lock()
        self._active_clients = 0

    def record(self, kind, client=None, size_bytes=0, duration_s=0.0, success=True, details=''):
        """Append one event and rewrite the stats file so nothing is lost.

        Every event carries the operation (kind), the client/session
        identifier, the file size, the duration in seconds (duration_s),
        the throughput in MB/s for uploads/downloads (throughput_mb_s),
        the number of active client sessions at the time of the event
        (concurrency), and the success/failure flag.
        """
        if kind == 'connect':
            self._active_clients += 1
        elif kind == 'disconnect':
            self._active_clients = max(0, self._active_clients - 1)
        throughput = 0.0
        if kind in ('upload', 'download') and duration_s > 0 and size_bytes > 0:
            throughput = size_bytes / duration_s / MB
        event = {
            'timestamp': time.time(),
            'kind': kind,
            'client': client,
            'size_bytes': int(size_bytes),
            'duration_s': round(duration_s, 6),
            'throughput_mb_s': round(throughput, 4),
            'concurrency': self._active_clients,
            'success': bool(success),
            'details': str(details),
        }
        with self._lock:
            self.events.append(event)
            self._save_locked()

    def _save_locked(self):
        payload = {'collected_at': time.time(), 'events': self.events}
        tmp = self.stats_file + '.tmp'
        try:
            with open(tmp, 'w') as f:
                json.dump(payload, f, indent=1)
            os.replace(tmp, self.stats_file)
        except OSError as e:
            print(f'[!] analysis: could not save stats: {e}', file=sys.stderr)

    def load(self):
        """Read previously saved events; an empty list if none exist yet."""
        if not os.path.exists(self.stats_file):
            return []
        try:
            with open(self.stats_file) as f:
                data = json.load(f)
            return data.get('events', [])
        except (OSError, ValueError) as e:
            print(f'[!] analysis: could not load stats: {e}', file=sys.stderr)
            return []


# module-level instance shared by server.py and file_commands.py
collector = Collector()


def _transfer_stats(events, kind):
    """Aggregate one transfer kind: counts, bytes, times, and MB/s rates."""
    es = [e for e in events if e['kind'] == kind]
    rates = [e['throughput_mb_s'] for e in es if e['throughput_mb_s'] > 0]
    return {
        'count': len(es),
        'ok_count': sum(1 for e in es if e['success']),
        'bytes': sum(e['size_bytes'] for e in es),
        'transfer_time_s': _summary([e['duration_s'] for e in es]),
        'rate_mb_s_avg': round(statistics.mean(rates), 3) if rates else 0.0,
        'rate_mb_s_max': round(max(rates), 3) if rates else 0.0,
    }


def _summary(values):
    """count / avg / median / max for a list of numbers (zeros when empty)."""
    if not values:
        return {'count': 0, 'avg': 0.0, 'median': 0.0, 'max': 0.0}
    return {
        'count': len(values),
        'avg': round(statistics.mean(values), 3),
        'median': round(statistics.median(values), 3),
        'max': round(max(values), 3),
    }


def _metrics(events):
    """Aggregate raw events into the summary metric dict."""
    response_s = [e['duration_s'] for e in events if e['kind'] == 'command']
    # third metric: peak concurrent clients from connect/disconnect events
    active = peak = 0
    for e in sorted((e for e in events if e['kind'] in ('connect', 'disconnect')),
                    key=lambda e: e['timestamp']):
        active += 1 if e['kind'] == 'connect' else -1
        peak = max(peak, active)
    return {
        'events_total': len(events),
        'connects': sum(1 for e in events if e['kind'] == 'connect'),
        'disconnects': sum(1 for e in events if e['kind'] == 'disconnect'),
        'commands': _summary(response_s),
        'errors': sum(1 for e in events if not e['success']),
        'uploads': _transfer_stats(events, 'upload'),
        'downloads': _transfer_stats(events, 'download'),
        'deletes': sum(1 for e in events if e['kind'] == 'delete'),
        'peak_concurrent_clients': peak,
        'bytes_moved_mb': round(sum(e['size_bytes'] for e in events
                                    if e['kind'] in ('upload', 'download')) / MB, 4),
    }


def summarize(events=None):
    """Return metric dict for the given events, defaulting to saved stats."""
    if events is None:
        events = collector.load()
    return _metrics(events)


def print_summary(stats_file=None):
    """Print a human-readable summary of the saved stats file."""
    c = Collector(stats_file) if stats_file else collector
    m = summarize(c.load())
    print(f'Network analysis summary ({c.stats_file}):')
    print(f'  events total: {m["events_total"]}')
    print(f'  connects: {m["connects"]}  disconnects: {m["disconnects"]}')
    print(f'  commands handled: {m["commands"]["count"]}'
          f'  avg response: {m["commands"]["avg"]:.3f} s  max: {m["commands"]["max"]:.3f} s')
    for kind in ('uploads', 'downloads'):
        t = m[kind]
        print(f'  {kind}: {t["count"]}  ok: {t["ok_count"]}  bytes: {t["bytes"]}'
              f'  rate avg: {t["rate_mb_s_avg"]:.3f} MB/s  max: {t["rate_mb_s_max"]:.3f} MB/s'
              f'  transfer avg: {t["transfer_time_s"]["avg"]:.3f} s')
    print(f'  deletes: {m["deletes"]}  errors: {m["errors"]}')
    print(f'  peak concurrent clients: {m["peak_concurrent_clients"]}')
    print(f'  bytes moved (upload+download): {m["bytes_moved_mb"]} MB')


def export_csv(filename=DEFAULT_CSV, events=None):
    """Write all events to a CSV file; returns the path used."""
    if events is None:
        events = collector.load()
    columns = ['timestamp', 'kind', 'client', 'size_bytes', 'duration_s',
               'throughput_mb_s', 'concurrency', 'success', 'details']
    with open(filename, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for e in events:
            writer.writerow({k: e.get(k, '') for k in columns})
    print(f'CSV results written to {filename} ({len(events)} events)')
    return filename


class TransferTimePredictor:
    """Predict transfer time in seconds: LLM if configured, else a heuristic.

    Inputs: file size in bytes, protocol name ('tcp'/'udp'), concurrency
    (number of parallel transfers). The LLM path needs an API key in the
    environment (see the module docstring for the provider order); without
    one, or on any failure, a simple bandwidth model is used so the extra
    credit menu option still returns an estimate.
    """

    DEFAULT_BANDWIDTH_MB_S = 100.0
    BASE_LATENCY_S = 0.02
    CONCURRENCY_FACTOR = 0.15
    PROTOCOL_BANDWIDTH = {'tcp': 100.0, 'udp': 120.0}

    # provider presets: (env var for the key, OpenAI-compatible base, model)
    PROVIDERS = (
        ('gemini', 'GEMINI_API_KEY',
         'https://generativelanguage.googleapis.com/v1beta/openai', 'gemini-3.1-flash-lite'),
        ('gemini', 'GOOGLE_API_KEY',
         'https://generativelanguage.googleapis.com/v1beta/openai', 'gemini-3.1-flash-lite'),
        ('deepseek', 'DEEPSEEK_API_KEY', 'https://api.deepseek.com/v1', 'deepseek-chat'),
        ('openai', 'OPENAI_API_KEY', 'https://api.openai.com/v1', 'gpt-4o-mini'),
    )
    # Google retires model names and overloads popular ones, so try others
    # when a Gemini model is missing (404) or busy (503).
    GEMINI_FALLBACK_MODELS = ('gemini-3.8-flash', 'gemini-3.5-flash',
                              'gemini-3.1-flash-lite', 'gemini-flash-latest')

    def __init__(self, api_base=None, timeout=30):
        self.timeout = timeout
        self.provider, self.api_key, self.api_base, self.model = self._resolve_config(api_base)
        self.last_source = 'heuristic'  # what the last predict() call actually used
        self.last_error = None

    @staticmethod
    def _resolve_config(api_base=None):
        """Pick the first configured provider; keys stay in the environment."""
        key = os.environ.get('ANALYSIS_LLM_API_KEY')
        if key:
            base = api_base or os.environ.get('ANALYSIS_LLM_API_BASE') or 'https://api.openai.com/v1'
            model = os.environ.get('ANALYSIS_LLM_MODEL', 'gpt-4o-mini')
            return 'custom', key, base.rstrip('/'), model
        for name, env_var, base, model in TransferTimePredictor.PROVIDERS:
            key = os.environ.get(env_var)
            if key:
                if api_base:
                    base = api_base
                return name, key, base.rstrip('/'), os.environ.get('ANALYSIS_LLM_MODEL', model)
        return 'none', None, None, None

    def configured(self):
        """True when an LLM provider key is available."""
        return bool(self.api_key)

    def heuristic(self, size_bytes, protocol='tcp', concurrency=1):
        """Simple model: transfer time = size/bandwidth + latency."""
        bw = self.PROTOCOL_BANDWIDTH.get(protocol.lower(), self.DEFAULT_BANDWIDTH_MB_S) * MB
        extra = self.BASE_LATENCY_S * (1 + self.CONCURRENCY_FACTOR * max(concurrency - 1, 0))
        return size_bytes / bw + extra

    def predict(self, size_bytes, protocol='tcp', concurrency=1):
        """Best estimate of transfer time in seconds."""
        self.last_source = 'heuristic'
        self.last_error = None
        try:
            seconds = self._predict_llm(size_bytes, protocol, concurrency)
            if seconds is not None and seconds > 0:
                self.last_source = 'llm'
                return seconds
        except Exception as e:  # any LLM failure falls back to the heuristic
            self.last_error = str(e)
            print(f'[!] LLM prediction failed, using heuristic: {e}', file=sys.stderr)
        return self.heuristic(size_bytes, protocol, concurrency)

    def _predict_llm(self, size_bytes, protocol, concurrency):
        if not self.api_key:
            return None
        bw = self.PROTOCOL_BANDWIDTH.get(protocol.lower(), self.DEFAULT_BANDWIDTH_MB_S)
        prompt = (
            f'Estimate how many seconds it takes to transfer {size_bytes} bytes over a '
            f'{protocol} connection when {concurrency} transfer(s) run at the same time. '
            f'Assume typical cloud-server throughput of about {bw:.0f} MB/s for {protocol} '
            f'(1 MB = 1000000 bytes) plus a small fixed latency. Answer with a decimal '
            f'number of seconds greater than zero, for example 0.35. Reply with the number only.'
        )
        models = [self.model]
        if self.provider == 'gemini':
            models += [m for m in self.GEMINI_FALLBACK_MODELS if m != self.model]
        last_error = None
        for model in models:
            attempts = 2 if self.provider == 'gemini' else 1  # 503 spikes are brief
            for attempt in range(attempts):
                try:
                    answer = self._chat(model, prompt)
                except urllib.error.HTTPError as e:
                    last_error = e
                    if e.code == 503 and attempt + 1 < attempts:
                        time.sleep(1)
                        continue
                    # 404 = retired name, 503 = busy; try the next model instead
                    if e.code not in (404, 503):
                        raise
                    break
                except (urllib.error.URLError, TimeoutError, OSError) as e:
                    last_error = e  # network hiccup: try the next model
                    break
                if answer is not None and answer > 0:
                    self.model = model  # report the model that actually answered
                    return answer
                break
        # Every model was busy: wait out the spike and try the primary once more.
        if isinstance(last_error, urllib.error.HTTPError) and last_error.code == 503:
            time.sleep(2)
            try:
                answer = self._chat(models[0], prompt)
            except (urllib.error.URLError, TimeoutError, OSError):
                answer = None
            if answer is not None and answer > 0:
                self.model = models[0]
                return answer
        if last_error:
            raise last_error
        raise ValueError('LLM returned no usable number')

    def _chat(self, model, prompt):
        """POST one prompt to the chat API and return the number in the reply."""
        body = json.dumps({
            'model': model,
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0,
        }).encode()
        req = urllib.request.Request(
            self.api_base + '/chat/completions',
            data=body,
            headers={'Content-Type': 'application/json',
                     'Authorization': f'Bearer {self.api_key}'},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read())
        content = data['choices'][0]['message']['content']
        match = re.search(r'[-+]?\d+(?:\.\d+)?', content)
        return float(match.group()) if match else None

    def compare(self, size_bytes, protocol='tcp', concurrency=1, events=None):
        """Prediction vs fallback vs measured data for the same transfer.

        Measured time is extrapolated from the average throughput of real
        upload/download events already recorded in the stats file.
        """
        if events is None:
            events = collector.load()
        predicted = self.predict(size_bytes, protocol, concurrency)
        transfers = [e for e in events
                     if e['kind'] in ('upload', 'download')
                     and e['success'] and e['throughput_mb_s'] > 0]
        rates = [e['throughput_mb_s'] for e in transfers]
        measured_rate = statistics.mean(rates) if rates else 0.0
        measured = (size_bytes / (measured_rate * MB) + self.BASE_LATENCY_S
                    if measured_rate else None)
        return {
            'predicted_s': predicted,
            'source': self.last_source,
            'provider': self.provider,
            'model': self.model,
            'error': self.last_error,
            'heuristic_s': self.heuristic(size_bytes, protocol, concurrency),
            'measured_s': measured,
            'measured_rate_mb_s': round(measured_rate, 4),
            'measured_samples': len(rates),
            'measured_bytes': sum(e['size_bytes'] for e in transfers),
        }


def format_comparison(result):
    """Return the prediction-vs-measured report as printable lines."""
    source = 'LLM' if result['source'] == 'llm' else 'heuristic fallback (no LLM available)'
    if result['source'] == 'llm':
        source += f' via {result["provider"]} ({result["model"]})'
    lines = [f'  AI prediction   : {result["predicted_s"]:.4f} s  [{source}]']
    lines.append(f'  Fallback model  : {result["heuristic_s"]:.4f} s')
    if result['measured_s'] is None:
        lines.append('  Measured data   : no completed transfers recorded yet')
    else:
        lines.append(f'  Measured data   : {result["measured_s"]:.4f} s'
                     f'  (avg throughput {result["measured_rate_mb_s"]} MB/s'
                     f' from {result["measured_samples"]} transfer(s))')
        diff = result['measured_s'] - result['predicted_s']
        pct = diff / result['measured_s'] * 100 if result['measured_s'] else 0.0
        lines.append(f'  Difference      : {diff:+.4f} s ({pct:+.1f}% of measured)')
        if result['measured_bytes'] < 10 * MB:
            lines.append(f'  Note            : measured from only '
                         f'{result["measured_bytes"] / MB:.4f} MB of real transfers, so '
                         f'extrapolating to larger files is rough')
    return lines


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == '--csv':
        filename = argv[1] if len(argv) > 1 else DEFAULT_CSV
        export_csv(filename)
        return 0
    if argv and argv[0] in ('--predict', 'predict'):
        if len(argv) < 4:
            print('usage: analysis.py predict <size_bytes> <protocol> <concurrency>')
            return 1
        size, protocol, concurrency = int(argv[1]), argv[2], int(argv[3])
        result = TransferTimePredictor().compare(size, protocol, concurrency)
        print(f'Transfer time for {size} bytes over {protocol} '
              f'with {concurrency} concurrent transfer(s):')
        for line in format_comparison(result):
            print(line)
        return 0
    print_summary()
    return 0


if __name__ == '__main__':
    sys.exit(main())
