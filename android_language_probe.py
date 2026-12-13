"""Paired language diagnostic on Android tasks with no valid written reviews.

Same storefront, app, sort and page size; only the requested UI language
changes. No inferred review nationality, no terminal classifications, no
rate-limit bypass, and no changes to the original collection databases.
"""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import json
import random
import shutil
import sqlite3
import time
from urllib.error import HTTPError
from urllib.parse import urlencode

from research_config import VALID_REVIEW
from safe_records import install_safe_parser
from retrieval_pilot import apply_limit, read_json, save_json

LANGUAGES={'de':'de','fr':'fr','br':'pt','jp':'ja','kr':'ko','in':'hi'}
BASELINE_RUN=48927170617
SAMPLE_PER_COUNTRY=10
BUDGET=15*60
SPACING=3

def choose(db, per_country=SAMPLE_PER_COUNTRY):
    rng=random.Random(68)
    targets=[]
    for country,language in LANGUAGES.items():
        rows=db.execute(f"""SELECT a.id FROM apps a
          WHERE a.platform='android' AND a.country=? AND NOT EXISTS
          (SELECT 1 FROM reviews r WHERE r.platform=a.platform AND r.app_id=a.id AND r.country=a.country AND {VALID_REVIEW})
          ORDER BY a.id""",(country,)).fetchall()
        ids=[r[0] for r in rows]
        rng.shuffle(ids)
        targets.extend((country,app,language) for app in ids[:per_country])
    rng.shuffle(targets)
    return targets

def valid_rows(rows):
    if not isinstance(rows,list): raise ValueError('Invalid review envelope')
    valid={}
    for item in rows:
        if not isinstance(item,dict): continue
        rid=item.get('reviewId'); stars=item.get('score'); body=item.get('content')
        if isinstance(rid,str) and rid.strip() and type(stars) is int and 1<=stars<=5 and isinstance(body,str) and body.strip():
            valid.setdefault(rid,(stars,body))
    return valid

def source_url(country,app,language):
    return 'https://play.google.com/store/apps/details?'+urlencode(dict(id=app,gl=country,hl=language))

def fetch(country,app,language):
    import google_play_scraper as gp
    return gp.review_page(app,lang=language,country=country,token=None,count=50)

def run(baseline,prior,output,state_path,*,fetcher=fetch,clock=time.time,pause=time.sleep,budget=BUDGET,per_country=SAMPLE_PER_COUNTRY):
    output.mkdir(parents=True,exist_ok=True)
    state_path.parent.mkdir(parents=True,exist_ok=True)
    state=read_json(state_path)
    if (output/'android_delta.sqlite').exists(): raise ValueError('Output already exists')
    with closing(sqlite3.connect(baseline.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]: raise ValueError('Invalid baseline')
        targets=choose(db,per_country)
        known_global=set(db.execute(f"SELECT app_id,id FROM reviews r WHERE platform='android' AND {VALID_REVIEW}"))
    with closing(sqlite3.connect(prior.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]: raise ValueError('Invalid prior iOS delta')
        prior_count=db.execute('SELECT count(*) FROM reviews').fetchone()[0]
    shutil.copy2(prior,output/'prior_ios_delta.sqlite')
    original_global=set(known_global)
    seen_country=set()
    events=[]
    comparisons=[]
    started=clock()
    blocked=False
    rng=random.Random(69)
    with closing(sqlite3.connect(output/'android_delta.sqlite')) as delta:
        delta.execute("""CREATE TABLE reviews(platform TEXT,app_id TEXT,country TEXT,id TEXT,stars INTEGER,body TEXT,source TEXT,PRIMARY KEY(platform,app_id,country,id))""")
        for country,app,local in targets:
            languages=['en',local]
            rng.shuffle(languages)
            results={}
            for language in languages:
                event=dict(country=country,app=app,language=language,new_country=0,new_global=0)
                limit=state.get('limits',{}).get('google_play',{})
                delay=max(0,state.get('last_request',0)+SPACING-clock())
                if blocked or limit.get('denied') or limit.get('until',0)>clock():
                    event['outcome']='source_deferred'
                elif clock()-started+delay+32>budget:
                    event['outcome']='time_deferred'
                else:
                    if delay: pause(delay)
                    stamp=clock()
                    state['last_request']=stamp
                    save_json(state_path,state)
                    try:
                        data,token=fetcher(country,app,language)
                        rows=valid_rows(data)
                        results[language]=set(rows)
                        for rid,(stars,body) in rows.items():
                            key=(country,app,rid)
                            if key not in seen_country:
                                seen_country.add(key)
                                delta.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',('android',app,country,rid,stars,body,source_url(country,app,language)))
                                event['new_country']+=1
                            if (app,rid) not in known_global:
                                known_global.add((app,rid));event['new_global']+=1
                        delta.commit()
                        event.update(outcome='valid_page' if rows else 'empty_unverified',rows=len(rows),rejected=len(data)-len(rows),has_next=bool(token))
                    except HTTPError as exc:
                        event.update(outcome='http_error',http=exc.code)
                        if exc.code in (401,403,429):
                            apply_limit(state,'google_play',exc.code,exc.headers.get('Retry-After') if exc.headers else None,clock())
                            blocked=True
                    except (OSError,ValueError,TypeError,KeyError) as exc:
                        event.update(outcome='invalid_or_transport_error',error_type=type(exc).__name__)
                    event['latency_seconds']=round(clock()-stamp,3)
                events.append(event)
                save_json(state_path,state)
                with (output/'requests.jsonl').open('a') as log: log.write(json.dumps(event)+'\n')
            if len(results)==2:
                en=results['en']; native=results[local]
                comparisons.append(dict(country=country,app=app,local_language=local,english_rows=len(en),local_rows=len(native),local_only=len(native-en),english_only=len(en-native),common=len(en&native)))
        stored=delta.execute('SELECT count(*) FROM reviews').fetchone()[0]
        if stored!=sum(e['new_country'] for e in events) or delta.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:
            raise RuntimeError('Delta integrity/accounting failure')
    outcomes=Counter(e['outcome'] for e in events)
    report=dict(baseline_run=BASELINE_RUN,sampled=len(targets),complete_pairs=len(comparisons),attempted=sum('latency_seconds' in e for e in events),
                elapsed_seconds=round(clock()-started,1),outcomes=dict(outcomes),new_review_country_records=stored,
                new_global_review_ids=len(known_global-original_global),local_only_positive_pairs=sum(x['local_only']>0 for x in comparisons),
                english_only_positive_pairs=sum(x['english_only']>0 for x in comparisons),
                local_positive_english_empty=sum(x['local_rows']>0 and x['english_rows']==0 for x in comparisons),
                english_positive_local_empty=sum(x['english_rows']>0 and x['local_rows']==0 for x in comparisons),
                pairs=comparisons,prior_ios_delta_rows=prior_count,collection_complete=False,automatic_scale=False,
                caveat='Language and storefront are request parameters, not reviewer attributes. Empty responses do not establish exhaustion. Sample only.')
    save_json(output/'report.json',report)
    save_json(output/'source_state.json',state)
    summary=['# Android language diagnostic','']+[f'{k}: {v}' for k,v in report.items() if k not in ('pairs','caveat')]+['',report['caveat']]
    (output/'summary.md').write_text('\n'.join(summary)+'\n')
    print('\n'.join(summary),flush=True)
    return report

if __name__=='__main__':
    install_safe_parser()
    run(Path('baseline/research.sqlite'),Path('prior/pilot-output/review_delta.sqlite'),
        Path('android-output'),Path('android-state/source_state.json'))
