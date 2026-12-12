"""Second-stage RSS diagnostic: test advertised next pages, not all apps."""
from collections import Counter
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import time
from typing import Callable
from urllib.error import HTTPError

from ios_pagination import empty_signature, last_next_conflict, pagination
from ios_sources import rss_urls
from retrieval_pilot import (Target, load_baseline, fetch, parse, apply_limit,
                             read_json, save_json, SPACING, BUDGET_SECONDS)

PRIOR_RUN = 49003688365

def classify(first, second, confirmation, app, country):
    """A blank following page alone does not establish exhaustion."""
    if not isinstance(first,dict) or not isinstance(first.get('feed'),dict):
        return 'unverified'
    feed=first['feed']
    rows,_,terminal,bad=parse('rss',first,Target(country,app,0,''))
    if not rows or bad: return 'unverified'
    if terminal: return 'source_terminal_reported'
    if not isinstance(second,dict) or not isinstance(second.get('feed'),dict):
        return 'unverified'
    following=second['feed']
    more,_,end,bad2=parse('rss',second,Target(country,app,0,'',rss_page=2))
    if more:
        previous={x[0] for x in rows}
        additional={x[0] for x in more}-previous
        if not additional: return 'duplicate_page'
        return 'source_terminal_reported' if end and not bad2 else 'additional_page'
    if (last_next_conflict(feed,1,app,country)
        and empty_signature(following,2,app,country)
        and isinstance(confirmation,dict) and isinstance(confirmation.get('feed'),dict)
        and empty_signature(confirmation['feed'],2,app,country)):
        return 'source_terminal_reported'
    return 'unverified'

def run(root:Path, prior:Path, output:Path, state_path:Path, *,
        fetcher:Callable=fetch, clock:Callable=time.time, pause:Callable=time.sleep,
        budget:int=BUDGET_SECONDS):
    output.mkdir(parents=True,exist_ok=True)
    state_path.parent.mkdir(parents=True,exist_ok=True)
    state=read_json(state_path)
    prior_state=read_json(prior/'source_state.json')
    for source,limit in prior_state.get('limits',{}).items():
        old=state.setdefault('limits',{}).setdefault(source,{})
        old.update(until=max(old.get('until',0),limit.get('until',0)),
                   strikes=max(old.get('strikes',0),limit.get('strikes',0)),
                   denied=bool(old.get('denied') or limit.get('denied')))
    for source,value in prior_state.get('last_request',{}).items():
        old=state.setdefault('last_request',{})
        old[source]=max(old.get(source,0),value)
    state['missing']=sorted(set(state.get('missing',[]))|set(prior_state.get('missing',[])))
    _,_,known,global_known,_=load_baseline(root,state)
    previous=[json.loads(line) for line in (prior/'requests.jsonl').read_text().splitlines()]
    targets=[Target(e['country'],e['app'],e['stored'],e['reason']) for e in previous
             if e['source']=='rss' and not e['control'] and e['outcome']=='valid_page'
             and e.get('next_cursor')=='2']
    if not targets or len(set((t.country,t.app) for t in targets))!=len(targets):
        raise ValueError('Missing or duplicate follow-up targets')
    start=clock()
    blocked=False
    events=[]
    outcomes=[]
    path=output/'review_delta.sqlite'
    if path.exists(): raise ValueError('Output already exists')
    with closing(sqlite3.connect((prior/'review_delta.sqlite').resolve().as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(path)) as db:
        if src.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]: raise ValueError('Invalid prior delta')
        src.backup(db)
        prior_count=db.execute('SELECT count(*) FROM reviews').fetchone()[0]
        for country,app,rid in db.execute('SELECT country,app_id,id FROM reviews'):
            known.add((country,app,rid)); global_known.add((app,rid))
        def request(t,page):
            nonlocal blocked
            url=rss_urls(t.country,t.app,page)[0]
            event=dict(country=t.country,app=t.app,page=page,url=url,new_country=0,new_global=0)
            limit=state.get('limits',{}).get('rss',{})
            delay=max(0,state.setdefault('last_request',{}).get('rss',0)+SPACING['rss']-clock())
            payload=None
            if blocked or limit.get('denied') or limit.get('until',0)>clock():
                event['outcome']='source_deferred'
            elif clock()-start+delay+22>budget:
                event['outcome']='time_deferred'
            else:
                if delay: pause(delay)
                stamp=clock()
                state['last_request']['rss']=stamp
                save_json(state_path,state)
                try:
                    candidate=fetcher(url,'rss')
                    rows,nxt,terminal,bad=parse('rss',candidate,replace(t,rss_page=page))
                    for rid,stars,body in rows:
                        key=(t.country,t.app,rid)
                        if key in known: continue
                        known.add(key)
                        db.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',('ios',t.app,t.country,rid,stars,body,url))
                        event['new_country']+=1
                        if (t.app,rid) not in global_known:
                            global_known.add((t.app,rid)); event['new_global']+=1
                    db.commit()
                    payload=candidate
                    event.update(outcome='valid_page' if rows else 'empty_unverified',rows=len(rows),next_cursor=nxt,rejected=bad)
                    links=candidate['feed'].get('link',[])
                    if isinstance(links,dict): links=[links]
                    event['links']=[{'rel':x.get('attributes',{}).get('rel'),'href':x.get('attributes',{}).get('href')}
                                    for x in links if isinstance(x,dict) and isinstance(x.get('attributes'),dict)] if isinstance(links,list) else []
                except HTTPError as exc:
                    event.update(outcome='http_error',http=exc.code)
                    if exc.code in (401,403,429):
                        apply_limit(state,'rss',exc.code,exc.headers.get('Retry-After') if exc.headers else None,clock())
                        blocked=True
                except (ValueError,TypeError,KeyError,OSError) as exc:
                    event.update(outcome='invalid_or_transport_error',error_type=type(exc).__name__)
                event['latency_seconds']=round(clock()-stamp,3)
            events.append(event)
            save_json(state_path,state)
            with (output/'requests.jsonl').open('a') as log: log.write(json.dumps(event)+'\n')
            return payload

        for t in targets:
            first=request(t,1)
            second=confirmation=None
            if first is not None:
                rows,nxt,terminal,bad=parse('rss',first,t)
                if rows and nxt=='2' and not terminal:
                    second=request(t,2)
                    if second is not None and empty_signature(second['feed'],2,t.app,t.country):
                        if last_next_conflict(first['feed'],1,t.app,t.country):
                            confirmation=request(t,2)
            result=classify(first,second,confirmation,t.app,t.country)
            outcomes.append(dict(country=t.country,app=t.app,classification=result))
        delta_count=db.execute('SELECT count(*) FROM reviews').fetchone()[0]
        if delta_count!=prior_count+sum(e['new_country'] for e in events):
            raise RuntimeError('Delta accounting mismatch')
        if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]: raise ValueError('Invalid result delta')
    counts=dict(Counter(x['classification'] for x in outcomes))
    report=dict(prior_run=PRIOR_RUN,targets=len(targets),requests_attempted=sum('latency_seconds' in x for x in events),
                elapsed_seconds=round(clock()-start,1),classifications=counts,details=outcomes,
                prior_delta_rows=prior_count,total_delta_rows=delta_count,new_country=delta_count-prior_count,
                new_global=sum(x['new_global'] for x in events),new_global_apps=len({(x['country'],x['app']) for x in events if x['new_global']}),
                rate_limited=blocked,collection_complete=False,automatic_scale=False,
                caveat='Source terminal reports are diagnostic evidence, not proof of every review in the store. No baseline checkpoints changed.')
    save_json(output/'followup_report.json',report)
    save_json(output/'source_state.json',state)
    summary=f"# RSS follow-up\n\nTargets: {len(targets)}; requests: {report['requests_attempted']}; elapsed: {report['elapsed_seconds']} seconds.\n\n"
    summary+='\n'.join(f'- {key}: {value}' for key,value in sorted(counts.items()))
    summary+=f"\n\nAdditional globally new review IDs: {report['new_global']}. Prior delta retained: {prior_count}. Total delta: {delta_count}.\n\nCollection remains incomplete; no automatic scale.\n"
    (output/'summary.md').write_text(summary)
    print(summary,flush=True)
    return report

if __name__=='__main__':
    run(Path('pilot-input'),Path('pilot-prior/pilot-output'),Path('pilot-output'),Path('pilot-state/source_state.json'))
