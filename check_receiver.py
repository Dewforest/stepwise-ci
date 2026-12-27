"""Join a Sentry Local receiver stream to the exact dispatch run by both IDs."""
from collections import defaultdict
import json
from pathlib import Path
from statistics import median
from sys import argv

def verify(folder):
    data = json.loads((folder / 'results.json').read_text())
    by_trace = defaultdict(list)
    for line in (folder / 'received.jsonl').read_text().splitlines():
        event = json.loads(line)
        by_trace[event['trace_id']].append(event)
    totals = defaultdict(list)
    for run in data['runs']:
        trace = run['trace']
        events = by_trace.pop(trace)
        roots = [x for x in events if x['type'] == 'transaction']
        spans = {x['span_id']: x for x in events if x['type'] == 'span'}
        if len(roots) != 1 or len(events) != 1 + len(spans) or len(spans) != len(run['spans']):
            raise ValueError(f'Missing, duplicate or unexpected events in {trace}')
        tokens = 0
        for sent in run['spans']:
            got = spans.pop(sent['span_id'])['attributes']
            fields = got['user'] | got['sdk']
            if fields['sentry.op'] != sent['op']:
                raise ValueError(f'Operation mismatch in {trace}')
            for name, value in sent['data'].items():
                expected = str(value).lower() if isinstance(value, bool) else str(value)
                if fields.get(name) != expected:
                    raise ValueError(f'Field mismatch in {trace} for {name}')
            if sent['op'] == 'gen_ai.chat':
                tokens += int(fields['gen_ai.usage.input_tokens']) + int(fields['gen_ai.usage.output_tokens'])
        if tokens != run['input'] + run['output']:
            raise ValueError(f'Token mismatch in {trace}')
        totals[run['policy']].append((run['correct'], tokens, roots[0]['duration_ms']))
    if by_trace:
        raise ValueError('Receiver contains unmatched traces')
    for policy, rows in totals.items():
        wins, tokens, ms = zip(*rows)
        if (sum(wins), sum(tokens)) != (data['summary'][policy]['correct'],data['summary'][policy]['tokens']):
            raise ValueError(f'Totals disagree for {policy}')
        print(f'{policy:8} {sum(wins)}/{len(rows)}   {sum(tokens)} tokens   {median(ms)} ms median')
    print(f"Matched {len(data['runs'])} traces and {sum(len(r['spans']) for r in data['runs'])} spans")

if __name__ == '__main__':
    verify(Path(argv[1]) if len(argv)>1 else Path(__file__).with_name('evidence'))
