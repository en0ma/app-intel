"""Bounded, non-destructive Apple review retrieval experiment.

No review exhaustion inference, no automatic scaling, no retrying a limited
source, no account/identity changes. Storefront is retrieval context only.
"""
from collections import Counter, defaultdict, deque
from contextlib import closing
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import json
from pathlib import Path
import random
import sqlite3
import time
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ios_pagination import feed_entries, pagination
from ios_sources import rss_urls, web_url, parse_web_page
from research_config import COUNTRIES, scope_id, VALID_REVIEW
from verify_collection import audit

BASELINE = 48927170617
SAMPLE_SIZE = 100
BUDGET_SECONDS = 25 * 60
SOURCES = ('rss', 'web')
SPACING = {'rss': 2.0, 'web': 12.0}

@dataclass(frozen=True)
class Target:
    country: str
    app: str
    count: int
    reason: str
    rss_page: int = 1
    web_offset: int = 0
    control: bool = False

def choose_sample(targets: list[Target], size: int = SAMPLE_SIZE) -> list[Target]:
    """Balanced storefront coverage, then round-robin reason/count strata."""
    rng = random.Random(62)
    groups: dict[str, dict[tuple[str,int],list[Target]]] = defaultdict(lambda: defaultdict(list))
    for t in targets:
        groups[t.country][(t.reason, min(t.count//10,4))].append(t)
    queues = {}
    for country in sorted(groups):
        buckets = []
        for key in sorted(groups[country]):
            items = sorted(groups[country][key], key=lambda x:x.app)
            rng.shuffle(items)
            buckets.append(deque(items))
        queue = deque()
        while any(buckets):
            for bucket in buckets:
                if bucket: queue.append(bucket.popleft())
        queues[country] = queue
    result = []
    while len(result)<size and any(queues.values()):
        for country in COUNTRIES:
            if queues.get(country) and len(result)<size:
                result.append(queues[country].popleft())
    return result

def read_json(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}

def save_json(path: Path, value: Any) -> None:
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True))
    tmp.replace(path)

def load_baseline(root: Path, state: dict, *, web_only: bool = False):
    all_targets = []
    controls = []
    known = set()
    known_global = set()
    missing = set(state.get('missing', []))
    reports = []
    for country in COUNTRIES:
        path = root/f'recovery-{country}-ios'/'research.sqlite'
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
            report = audit(db,country,'ios')
            reports.append({k:v for k,v in report.items() if k!='outstanding'})
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'ios_source_limits' in tables:
                for source,until,strikes,denied in db.execute("SELECT source,until,strikes,denied FROM ios_source_limits WHERE country=?", (country,)):
                    if source not in SOURCES: continue
                    old = state.setdefault('limits',{}).setdefault(source,{})
                    old.update(until=max(old.get('until',0),until), strikes=max(old.get('strikes',0),strikes), denied=bool(old.get('denied',False) or denied))
            if 'ios_web_missing' in tables:
                missing.update(url for url, in db.execute('SELECT url FROM ios_web_missing'))
            for app,rid in db.execute(f'SELECT app_id,id FROM reviews r WHERE {VALID_REVIEW}'):
                known.add((country,app,rid)); known_global.add((app,rid))
            cursors = {}
            for ctx,cur,nxt,terminal in db.execute("SELECT context,cursor,next_cursor,terminal FROM review_pages WHERE scope=? ORDER BY rowid", (scope_id(),)):
                cursors[ctx] = (cur,nxt,terminal)
            for row in report['outstanding']:
                ctx = row['context']
                _,app,_ = ctx.split(':')
                cur,nxt,terminal = cursors.get(ctx,('',None,0))
                pos = nxt if isinstance(nxt,str) and (nxt.isdigit() or nxt.startswith('web:')) else cur
                rss = int(pos) if isinstance(pos,str) and pos.isdigit() and 1<=int(pos)<=10 else 1
                web = int(pos[4:]) if isinstance(pos,str) and pos.startswith('web:') and pos[4:].isdigit() and int(pos[4:])<=500 else 0
                all_targets.append(Target(country,app,row['valid_reviews'],row['reason'],rss,web))
            # A known-positive control tests current availability, not exhaustion.
            if country in ('us','gb','de','ng'):
                row = db.execute(f'SELECT app_id,count(*) FROM reviews r WHERE {VALID_REVIEW} GROUP BY app_id HAVING count(*)>=50 ORDER BY count(*) DESC,app_id LIMIT 1').fetchone()
                if row: controls.append(Target(country,row[0],row[1],'POSITIVE_CONTROL',control=True))
    state['missing'] = sorted(missing)
    if web_only:
        eligible=[t for t in all_targets if web_url(t.country,t.app,t.web_offset) not in missing]
        state['web_sample_pool']={'unresolved':len(all_targets),'eligible':len(eligible),'known_404':len(all_targets)-len(eligible)}
        all_targets=eligible
    return choose_sample(all_targets), controls, known, known_global, reports

def fetch(url: str, source: str) -> dict:
    headers = {'Accept':'application/json','User-Agent':'AppIntel/1.0'}
    if source=='web':
        headers.update(Origin='https://apps.apple.com', Referer='https://apps.apple.com/')
    with urlopen(Request(url,headers=headers), timeout=20) as response:
        return json.load(response)

def parse(source: str, payload: dict, target: Target):
    if source=='web':
        rows,nxt,terminal,rejected = parse_web_page(payload,target.country,target.app,target.web_offset)
        return rows,nxt,False,rejected
    if not isinstance(payload,dict) or not isinstance(payload.get('feed'),dict):
        raise ValueError('Invalid feed envelope')
    feed = payload['feed']
    rows=[]; rejected=0
    for item in feed_entries(feed):
        if isinstance(item,dict) and 'im:rating' not in item and 'im:name' in item: continue
        try:
            rid=item['id']['label']; stars=int(item['im:rating']['label']); body=item['content']['label']
            if not isinstance(rid,str) or not rid.strip() or not isinstance(body,str) or not body.strip() or not 1<=stars<=5: raise ValueError()
            rows.append((rid,stars,body))
        except (KeyError,TypeError,ValueError,AttributeError): rejected+=1
    nxt,terminal=pagination(feed,target.rss_page,target.app,target.country,bool(rows))
    return rows,nxt,bool(terminal and rows and not rejected),rejected

def apply_limit(state: dict, source: str, code: int, retry_after: str|None, now: float) -> None:
    old=state.setdefault('limits',{}).setdefault(source,{})
    strikes=old.get('strikes',0)+1
    delay=min(14400,1800*2**min(strikes-1,3))
    if retry_after:
        try: delay=max(delay,int(retry_after))
        except ValueError:
            try: delay=max(delay,parsedate_to_datetime(retry_after).timestamp()-now)
            except (ValueError,TypeError,OverflowError): pass
    old.update(strikes=strikes,until=max(old.get('until',0),now+delay),denied=bool(old.get('denied',False) or code in (401,403)))

def run(root: Path, output: Path, state_path: Path, *, fetcher: Callable=fetch,
        clock: Callable=time.time, pause: Callable=time.sleep, budget: int=BUDGET_SECONDS,
        sources: tuple[str,...]=SOURCES, prior: Path|None=None) -> dict:
    output.mkdir(parents=True,exist_ok=True)
    state_path.parent.mkdir(parents=True,exist_ok=True)
    state=read_json(state_path)
    if prior is not None:
        previous=read_json(prior/'source_state.json')
        for source,limit in previous.get('limits',{}).items():
            old=state.setdefault('limits',{}).setdefault(source,{})
            old.update(until=max(old.get('until',0),limit.get('until',0)), strikes=max(old.get('strikes',0),limit.get('strikes',0)), denied=bool(old.get('denied') or limit.get('denied')))
        for source,value in previous.get('last_request',{}).items():
            old=state.setdefault('last_request',{})
            old[source]=max(old.get(source,0),value)
        state['missing']=sorted(set(state.get('missing',[]))|set(previous.get('missing',[])))
    if sources==('web',):
        targets,controls,known,global_known,baseline=load_baseline(root,state,web_only=True)
    else:
        targets,controls,known,global_known,baseline=load_baseline(root,state)
    missing=set(state['missing'])
    started=clock()
    blocked_this_run=set()
    events=[]
    state.setdefault('last_request',{})
    with closing(sqlite3.connect(output/'review_delta.sqlite')) as delta:
        delta.execute("""CREATE TABLE IF NOT EXISTS reviews(
          platform TEXT,app_id TEXT,country TEXT,id TEXT,stars INTEGER,body TEXT,source TEXT,
          PRIMARY KEY(platform,app_id,country,id))""")
        prior_count=0
        if prior is not None:
            with closing(sqlite3.connect((prior/'review_delta.sqlite').resolve().as_uri()+'?mode=ro',uri=True)) as old_db:
                if old_db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]: raise ValueError('Invalid prior delta')
                old_db.backup(delta)
            prior_count=delta.execute('SELECT count(*) FROM reviews').fetchone()[0]
            for country,app,rid in delta.execute('SELECT country,app_id,id FROM reviews'):
                known.add((country,app,rid)); global_known.add((app,rid))
        original_global=set(global_known)
        for t in controls+targets:
            for source in sources:
                url=rss_urls(t.country,t.app,t.rss_page)[0] if source=='rss' else web_url(t.country,t.app,t.web_offset)
                event=dict(country=t.country,app=t.app,reason=t.reason,stored=t.count,control=t.control,source=source,url=url,rows=0,new_country=0,new_global=0)
                limit=state.get('limits',{}).get(source,{})
                if source in blocked_this_run or limit.get('denied') or limit.get('until',0)>clock():
                    event.update(outcome='source_deferred',next_eligible=limit.get('until'),denied=bool(limit.get('denied')))
                elif source=='web' and url in missing:
                    event.update(outcome='known_404')
                else:
                    delay=max(0,state['last_request'].get(source,0)+SPACING[source]-clock())
                    if clock()-started+delay+22>budget:
                        event.update(outcome='time_deferred')
                    else:
                        if delay: pause(delay)
                        request_start=clock()
                        state['last_request'][source]=request_start
                        save_json(state_path,state)
                        try:
                            payload=fetcher(url,source)
                            rows,nxt,terminal,rejected=parse(source,payload,t)
                            for rid,stars,body in rows:
                                if not isinstance(body,str) or not body.strip() or not rid.strip() or not 1<=stars<=5: continue
                                key=(t.country,t.app,rid)
                                if key in known: continue
                                known.add(key)
                                delta.execute('INSERT OR IGNORE INTO reviews VALUES(?,?,?,?,?,?,?)',('ios',t.app,t.country,rid,stars,body,url))
                                event['new_country']+=1
                                global_key=(t.app,rid)
                                if global_key not in global_known:
                                    global_known.add(global_key)
                                    event['new_global']+=1
                            delta.commit()
                            event.update(outcome='valid_page' if rows else 'empty_unverified',rows=len(rows),rejected=rejected,next_cursor=nxt,source_terminal_reported=terminal)
                        except HTTPError as exc:
                            event.update(outcome='http_error',http=exc.code)
                            if exc.code in (401,403,429):
                                apply_limit(state,source,exc.code,exc.headers.get('Retry-After') if exc.headers else None,clock())
                                blocked_this_run.add(source)
                                event['next_eligible']=state['limits'][source]['until']
                            elif exc.code==404 and source=='web':
                                missing.add(url); state['missing']=sorted(missing)
                        except (OSError,ValueError,TypeError,KeyError) as exc:
                            event.update(outcome='invalid_or_transport_error',error_type=type(exc).__name__)
                        event['latency_seconds']=round(clock()-request_start,3)
                events.append(event)
                save_json(state_path,state)
                with (output/'requests.jsonl').open('a') as log:
                    log.write(json.dumps(event)+'\n')
        delta_count=delta.execute('SELECT count(*) FROM reviews').fetchone()[0]
        if delta_count!=prior_count+sum(e['new_country'] for e in events):
            raise RuntimeError('Delta accounting mismatch')
    metrics={}
    for source in sources:
        selected=[e for e in events if e['source']==source and not e['control']]
        attempted=[e for e in selected if 'latency_seconds' in e]
        positive={ (e['country'],e['app']) for e in selected if e['new_global'] }
        metrics[source]=dict(sampled=len(selected),attempted=len(attempted),outcomes=dict(Counter(e['outcome'] for e in selected)),
            new_country=sum(e['new_country'] for e in selected),new_global=sum(e['new_global'] for e in selected),
            apps_with_new_global=len(positive),control_valid_pages=sum(e['source']==source and e['control'] and e['outcome']=='valid_page' for e in events),
            rate_limited=source in blocked_this_run,next_eligible=state.get('limits',{}).get(source,{}).get('until'),
            candidate_for_further_test=len(attempted)>=10 and len(positive)>=3 and len(positive)/len(attempted)>=0.1 and source not in blocked_this_run)
    report=dict(baseline_run=BASELINE,baseline=baseline,sample_size=len(targets),controls=len(controls),elapsed_seconds=round(clock()-started,1),
        sample_method='Deterministic balanced storefront/reason/count strata; known 404 URLs excluded in web-only mode; diagnostic, not a population estimate.',
        web_sample_pool=state.get('web_sample_pool'),prior_delta_rows=prior_count,additional_review_country_records=delta_count-prior_count,
        metrics=metrics,delta_review_country_records=delta_count,new_global_review_ids=len(global_known-original_global),
        sample=[vars(t) for t in targets],events=len(events),collection_complete=False,automatic_scale=False,
        caveat='A one-page diagnostic cannot establish review exhaustion. Existing source rows and checkpoints are untouched.')
    save_json(output/'pilot_report.json',report)
    save_json(output/'source_state.json',state)
    lines=['# Apple retrieval experiment','',f"Sample: {len(targets)} unresolved application-country tasks + {len(controls)} controls.",'',
           '| Source | Attempted sample tasks | New global review IDs | Apps with new IDs | Candidate |','|---|---:|---:|---:|---|']
    for source,m in metrics.items():
        lines.append(f"| {source} | {m['attempted']} | {m['new_global']} | {m['apps_with_new_global']} | {m['candidate_for_further_test']} |")
    lines += ['',f"Additional review-country records: {delta_count-prior_count}. Total delta including prior: {delta_count}.",'Collection remains incomplete. No automatic full run or opportunity analysis.']
    (output/'summary.md').write_text('\n'.join(lines)+'\n')
    print('\n'.join(lines),flush=True)
    return report

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--web-only',action='store_true')
    parser.add_argument('--prior',type=Path)
    args=parser.parse_args()
    run(Path('pilot-input'),Path('pilot-output'),Path('pilot-state/source_state.json'),
        sources=('web',) if args.web_only else SOURCES, prior=args.prior)
