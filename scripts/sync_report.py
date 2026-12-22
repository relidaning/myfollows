"""Generate a bounded, local HTML report from daily UTC sync logs."""
import argparse
import datetime as dt
import html
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'web'))
from runtime import LOG_DIR


def aggregate(root, days=7, today=None, mode="sync"):
    prefix = mode + "_operation "
    today = today or dt.datetime.now(dt.timezone.utc).date()
    rows = []
    malformed = 0
    for offset in range(days - 1, -1, -1):
        date = today - dt.timedelta(days=offset)
        path = root / f'{date}.log'
        operations = []
        if path.exists():
            # Bound IO to 8 MiB per day; report truncation as incomplete coverage.
            with path.open('rb') as stream:
                raw = stream.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                malformed += 1
                raw = raw[:8 * 1024 * 1024].rsplit(b'\n', 1)[0]
            for line in raw.splitlines():
                try:
                    event = json.loads(line)['event']
                    if not event.startswith(prefix):
                        continue
                    op = json.loads(event[len(prefix):])
                    if mode == 'summary':
                        op['ok'] = op['status'] in ('ready', 'classified')
                        op['fetched'] = int(op['status'] == 'ready')
                    if not isinstance(op['ok'], bool) or op['duration_seconds'] < 0 or op['fetched'] < 0:
                        raise ValueError()
                    operations.append(op)
                except (ValueError, KeyError, TypeError):
                    malformed += 1
        for platform in ('douyin', 'youtube'):
            selected = [op for op in operations if op.get('platform') == platform]
            count = len(selected)
            rows.append({'date': str(date), 'platform': platform, 'count': count,
                         'failures': sum(not op['ok'] for op in selected),
                         'seconds': sum(op['duration_seconds'] for op in selected),
                         'fetched': sum(op['fetched'] for op in selected), 'file_present': path.exists()})
    return rows, malformed


def render(rows, malformed, mode="sync"):
    title = "Summary attempts" if mode == "summary" else "Sync history"
    items = "Summaries generated" if mode == "summary" else "Items fetched"
    coverage = ("Each attempt is counted, including retries. Unavailable and failed attempts count as failures. Title-only tags do not count as summaries."
                if mode == "summary" else
                "Scheduled, startup and background manual operations. Partial syncs count as failures. Fetched items include existing videos.")
    body = []
    for row in rows:
        count = row['count']
        failure = f"{row['failures'] / count:.0%}" if count else 'unavailable'
        duration = f"{row['seconds'] / count:.1f}" if count else 'unavailable'
        body.append(f"<tr><td>{html.escape(row['date'])}</td><td>{row['platform']}</td>"
                    f"<td><meter min='0' max='{max(1, max(r['count'] for r in rows))}' value='{count}'></meter> {count}</td>"
                    f"<td>{failure}</td><td>{duration}</td><td>{row['fetched']}</td>"
                    f"<td>{'present' if row['file_present'] else 'missing'}</td></tr>")
    return ("<!doctype html><meta charset='utf-8'><title>Sync history</title>"
            "<style>body{font:16px system-ui;max-width:1100px;margin:40px auto;padding:16px}"
            "td,th{padding:10px;text-align:left}meter{width:100px}</style>"
            f"<h1>{title} · UTC daily buckets</h1>"
            f"<p>Generated {dt.datetime.now(dt.timezone.utc).isoformat()}. Skipped malformed records / truncated files: {malformed}.</p>"
            f"<p>{coverage} Missing records mean unavailable coverage.</p>"
            "<table><tr><th>Date (UTC)</th><th>Platform</th><th>Runs</th><th>Failure rate</th>"
            f"<th>Mean duration (s)</th><th>{items}</th><th>Log coverage</th></tr>" + ''.join(body) + '</table>')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--logs', type=Path, default=LOG_DIR)
    parser.add_argument('--days', type=int, choices=range(1, 32), default=7)
    parser.add_argument('--output', type=Path, default=Path('/tmp/myfollows-sync-report.html'))
    parser.add_argument('--mode', choices=('sync', 'summary'), default='sync')
    args = parser.parse_args()
    args.output.write_text(render(*aggregate(args.logs, args.days, mode=args.mode), mode=args.mode), encoding='utf-8')
    print(args.output)
