#!/usr/bin/env python3
"""Optional consumer probe of GTI discovery, assertion failures and result accounting."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

SOURCE = '''import std.testing;
namespace probe {
  mut int visits = 0;
  [[test]] void a_failure() {
    std::testing::check_string_eq("actual", "expected");
  }
  [[test]] void b_fresh_process() {
    visits++;
    std::testing::check_eq!(visits, 1);
  }
  [[test]] void c_fresh_process() {
    visits++;
    std::testing::check_eq!(visits, 1);
  }
}
'''


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gti', default='gti')
    parser.add_argument('--logs', type=Path, required=True, help='Directory for retained stdout/stderr and commands')
    args = parser.parse_args()
    compiler = shutil.which(args.gti)
    require(compiler is not None, 'GTI compiler not found')
    args.logs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='gtiup-test-facilities-') as temporary:
        root = Path(temporary)
        (root / 'gti.toml').write_text('manifest-version = 1\n[package]\nname="facility-probe"\nversion="0.1.0"\n[targets.probe]\nkind="test"\nroot="probe.gti"\n')
        (root / 'probe.gti').write_text(SOURCE)

        def run(label, options, expected_code):
            command = [compiler, 'test', 'probe', '--release', '--offline', '--format', 'json', '--timeout', '15s', *options]
            result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=180)
            (args.logs / (label + '.jsonl')).write_text(result.stdout)
            (args.logs / (label + '.stderr')).write_text(result.stderr)
            (args.logs / (label + '.command.json')).write_text(json.dumps(command))
            require(result.returncode == expected_code, f'{label}: expected exit {expected_code}, got {result.returncode}; see {args.logs}')
            events = [json.loads(line) for line in result.stdout.splitlines()]
            require(events and all(e['schema_version'] == 1 for e in events), f'{label}: invalid JSON events')
            summaries = [e for e in events if e['event'] == 'run_finished']
            require(len(summaries) == 1, f'{label}: missing or duplicate summary')
            return events, summaries[0]

        events, summary = run('list', ['--list'], 0)
        catalog = next(e for e in events if e['event'] == 'suite_discovered')['tests']
        require({t['name'] for t in catalog} == {'probe::a_failure', 'probe::b_fresh_process', 'probe::c_fresh_process'}, 'discovery omitted or invented tests')
        require(summary['list_only'] and summary['started'] == summary['completed'] == 0, 'listing executed cases')

        for jobs in ('1', '3'):
            events, summary = run('failure-jobs-' + jobs, ['--jobs', jobs], 70)
            finished = [e for e in events if e['event'] == 'test_finished']
            require(summary['complete'] and summary['selected'] == summary['started'] == summary['completed'] == 3, 'failure lost later cases')
            require(summary['passed'] == 2 and summary['failed'] == 1, 'failure classified incorrectly')
            failure = next(e for e in finished if e['name'] == 'probe::a_failure')
            require(failure['status'] == 'failed' and all(s in failure['output'] for s in ('actual', 'expected', 'probe.gti')), 'assertion lost values or source location')

        _, summary = run('exact', ['--filter', 'probe::b_fresh_process', '--exact'], 0)
        require(summary['selected'] == summary['passed'] == 1 and summary['skipped'] == 2, 'exact filtering failed')
        _, summary = run('skip', ['--skip', 'a_failure', '--jobs', '2'], 0)
        require(summary['selected'] == summary['passed'] == 2 and summary['skipped'] == 1, 'skip filtering failed')
        # Empty selection is a failing command, not a successful zero-test run.
        _, summary = run('empty', ['--filter', 'does_not_exist'], 1)
        require(not summary['complete'] and summary['selected'] == 0, 'empty selection reported complete')
        _, summary = run('allow-empty', ['--filter', 'does_not_exist', '--allow-empty'], 0)
        require(summary['complete'] and summary['selected'] == 0, 'explicit empty selection failed')
    print(f'GTI test-facility consumer probes passed; logs: {args.logs}')


if __name__ == '__main__':
    main()
