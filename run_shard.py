"""Restore the latest validated checkpoint; run bounded, resumable collection slices."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from typing import Any
from research_config import COUNTRIES, PLATFORMS, TERMS, SEARCH_LIMIT, REVIEW_TARGET
from verify_collection import audit, read_audit, reopen

ROOT = Path('results')
DB = ROOT/'research.sqlite'
BASELINE_RUN = 48827396164  # Verified run 58; optional after retention expiry.
BRANCH = 'research/app-intelligence'


def candidates(pages: list[dict[str, Any]], name: str, current: int) -> list[int]:
    """Select recent own-branch artifacts, plus the verified baseline if retained."""
    ids = {int(a['workflow_run']['id']) for p in pages for a in p['artifacts']
           if a['name'] == name and not a['expired'] and a.get('workflow_run')
           and a['workflow_run']['head_branch'] == BRANCH
           and a['workflow_run']['head_repository_id'] == a['workflow_run']['repository_id']
           and int(a['workflow_run']['id']) < current}
    recent = set(sorted(ids)[-3:])
    if BASELINE_RUN in ids:
        recent.add(BASELINE_RUN)
    return sorted(recent)


def write_report(report: dict[str, Any]) -> None:
    ROOT.mkdir(exist_ok=True)
    (ROOT/'coverage.json').write_text(json.dumps(report, indent=2))
    (ROOT/'status.json').write_text(json.dumps(dict(status='complete' if report['complete'] else 'partial',
        country=report['country'], platform=report['platform'])))
    flag = ROOT/'complete.flag'
    if report['complete']:
        flag.touch()
    else:
        flag.unlink(missing_ok=True)
    print('COLLECTION', json.dumps({k:v for k,v in report.items() if k != 'outstanding'}), flush=True)


def restore(country: str, platform: str) -> None:
    from reconcile import reconcile
    repo = os.environ['GITHUB_REPOSITORY']
    current = int(os.environ['GITHUB_RUN_ID'])
    name = f'recovery-{country}-{platform}'
    response = subprocess.check_output(['gh','api','--paginate','--slurp',f'repos/{repo}/actions/artifacts?name={name}&per_page=100'], text=True)
    paths: list[tuple[int, int, Path]] = []
    for run in candidates(json.loads(response), name, current):
        folder = Path('recovery-input')/str(run)
        result = subprocess.run(['gh','run','download',str(run),'--repo',repo,'--name',name,'--dir',str(folder)], check=False)
        if result.returncode == 0 and (folder/'research.sqlite').is_file():
            paths.append((run, 1, folder/'research.sqlite'))
    if DB.is_file():
        cache = Path('recovery-input/cache/research.sqlite')
        cache.parent.mkdir(parents=True, exist_ok=True)
        DB.replace(cache)
        match = re.search(r'checkpoint-v11-[a-z]+-(?:ios|android)-(\d+)-', os.getenv('RECOVERY_CACHE_KEY',''))
        paths.append((int(match[1]) if match else 0, 0, cache))
    if not paths:
        raise RuntimeError('No recovery snapshots; refusing a silent cold restart')
    recovered = reconcile([p for _,_,p in sorted(paths)], DB, country, platform)
    (ROOT/'recovery_report.json').write_text(json.dumps(recovered, indent=2))
    for flag in ('complete.flag','recovery_blocked.flag','status.json'):
        (ROOT/flag).unlink(missing_ok=True)
    with sqlite3.connect(DB) as db:
        before = audit(db,country,platform)
        count = reopen(db,before)
        after = audit(db,country,platform)
        if (before['applications'],before['stored_reviews']) != (after['applications'],after['stored_reviews']):
            raise RuntimeError('Reopening changed raw evidence')
    print(f'Reopened {count} unsupported completion checkpoints; evidence retained', flush=True)
    write_report(after)


def collect_slice(country: str, platform: str, index: int) -> None:
    before = read_audit(DB,country,platform)
    if before['complete'] or (ROOT/'recovery_blocked.flag').exists():
        write_report(before)
        return
    env = dict(os.environ, STRICT_COVERAGE='1', COLLECTION_BUDGET_SECONDS='900',
               REVIEW_WORKERS='1', ANDROID_SEARCH_INTERVAL='8', IOS_SLICE_INDEX=str(index))
    command = [sys.executable,'-u','collect.py','--countries',country,'--platform',platform,
               '--limit',str(SEARCH_LIMIT),'--reviews',str(REVIEW_TARGET),'--terms',TERMS]
    result = subprocess.run(command, env=env, check=False)
    after = read_audit(DB,country,platform)
    write_report(after)
    if after['applications'] < before['applications'] or after['stored_reviews'] < before['stored_reviews']:
        raise RuntimeError('Collector lost evidence')
    if result.returncode not in (0,75):
        raise RuntimeError(f'Collector failed with exit {result.returncode}')
    if platform == 'android' and not after['missing_searches'] and after['outstanding']:
        run_marker = os.getenv('GITHUB_RUN_ID','local')+':'+os.getenv('GITHUB_RUN_ATTEMPT','1')
        with sqlite3.connect(DB) as db:
            attempted = {ctx for ctx, in db.execute("SELECT context FROM task_status WHERE status IN ('EMPTY_TERMINAL_UNVERIFIED','REJECTED_TERMINAL') AND detail=?", (run_marker,))}
        if all(r['context'] in attempted for r in after['outstanding']):
            (ROOT/'recovery_blocked.flag').touch()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=('restore','slice','report'))
    parser.add_argument('country', choices=COUNTRIES)
    parser.add_argument('platform', choices=PLATFORMS)
    parser.add_argument('index', type=int, nargs='?', default=1)
    args = parser.parse_args()
    if args.operation == 'restore':
        restore(args.country,args.platform)
    elif args.operation == 'slice':
        collect_slice(args.country,args.platform,args.index)
    else:
        write_report(read_audit(DB,args.country,args.platform))
