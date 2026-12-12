"""Audit a licensed historical review archive; never count it as live collection.

Only aggregate diagnostics are published. Exact app ID, storefront, review ID,
rating, text and date are required for potential recovery matches.
"""
import csv
from collections import Counter
from contextlib import closing
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.request import Request, urlopen
from urllib.parse import urlsplit
import zipfile

from research_config import COUNTRIES, VALID_REVIEW
from verify_collection import audit

DOI='10.17632/75g52mjmpf.2'
PAGE='https://data.mendeley.com/datasets/75g52mjmpf/2'
ARCHIVE='https://api.data.mendeley.com/datasets/75g52mjmpf/zip?version=2'
MAX_BYTES=150*1024*1024
ALIASES={
    'app':('appid','appleappid','trackid','applicationid'),
    'country':('country','countrycode','storefront','appcountry'),
    'review':('reviewid','customerreviewid'),
    'body':('review','reviewtext','text','body','content'),
    'stars':('rating','stars','score','starrating'),
    'date':('reviewdate','reviewedat','date','createdat'),
}

def normalized(value):
    return re.sub('[^a-z0-9]','',value.lower())

def columns(headers):
    result={}
    for field,aliases in ALIASES.items():
        hits=[h for h in headers if normalized(h) in aliases]
        if len(hits)==1: result[field]=hits[0]
    return result

def parse_row(row,mapping):
    if set(mapping)!=set(ALIASES): return None
    try:
        app=row[mapping['app']].strip().removeprefix('id')
        country=row[mapping['country']].strip().lower()
        rid=row[mapping['review']].strip()
        body=row[mapping['body']].strip()
        stars=int(row[mapping['stars']])
        date=row[mapping['date']].strip()
        when=datetime.fromisoformat(date.replace('Z','+00:00')).date()
        if not app.isdigit() or country not in COUNTRIES or not rid.isdigit() or not body or not 1<=stars<=5:
            return None
        return country,app,rid,when.isoformat()
    except (TypeError,ValueError,KeyError,AttributeError):
        return None

def download(url,path):
    req=Request(url,headers={'User-Agent':'AppIntel-Archive-Audit/1.0','Accept':'application/zip,application/json'})
    with urlopen(req,timeout=45) as response:
        kind=response.headers.get('Content-Type','')
        if 'json' in kind:
            data=json.load(response)
            link=data if isinstance(data,str) else next((data[k] for k in ('url','download_url','downloadUrl','uri','href') if isinstance(data,dict) and isinstance(data.get(k),str)),None)
            if not link or urlsplit(link).scheme!='https':
                raise ValueError('Archive API did not return HTTPS download URI')
            req=Request(link,headers={'User-Agent':'AppIntel-Archive-Audit/1.0'})
            with urlopen(req,timeout=45) as source: copy_bounded(source,path)
        else: copy_bounded(response,path)

def copy_bounded(source,path):
    size=0
    with path.open('wb') as out:
        while True:
            block=source.read(1024*1024)
            if not block: break
            size+=len(block)
            if size>MAX_BYTES: raise ValueError('Archive exceeds diagnostic byte budget')
            out.write(block)

def inspect(path,outstanding,known):
    seen=set(); matches=Counter(); stats=Counter(); files=[]; dates=[]
    with zipfile.ZipFile(path) as archive:
        if sum(x.file_size for x in archive.infolist())>MAX_BYTES*4:
            raise ValueError('Archive expanded size exceeds diagnostic budget')
        for member in archive.infolist():
            if member.is_dir(): continue
            entry={'file':member.filename,'bytes':member.file_size}
            files.append(entry)
            if not member.filename.lower().endswith('.csv'): continue
            with archive.open(member) as stream, io.TextIOWrapper(stream,encoding='utf-8-sig',errors='strict',newline='') as text:
                reader=csv.DictReader(text)
                headers=reader.fieldnames or []
                mapping=columns(headers)
                entry.update(headers=headers,missing_fields=sorted(set(ALIASES)-set(mapping)))
                count=0; valid=0
                for row in reader:
                    count+=1
                    item=parse_row(row,mapping)
                    if item is None: continue
                    valid+=1
                    country,app,rid,date=item
                    key=country,app,rid
                    if key in seen: continue
                    seen.add(key)
                    dates.append(date)
                    if (country,app) not in outstanding: continue
                    stats['matching_review_ids']+=1
                    if key in known: stats['already_stored']+=1
                    else:
                        stats['potential_historical_additions']+=1
                        matches[(country,app)]+=1
                entry.update(rows=count,valid_exact_identity_rows=valid)
                stats['csv_rows']+=count
                stats['valid_exact_identity_rows']+=valid
    return dict(files=files,counts=dict(stats),matching_unresolved_tasks=len(matches),
                potential_historical_additions_by_country=dict(Counter({country:sum(n for (c,_),n in matches.items() if c==country) for country in COUNTRIES})),
                earliest_date=min(dates) if dates else None,latest_date=max(dates) if dates else None,
                historical_target_candidates=sum(n+outstanding[k]>=50 for k,n in matches.items()))

def main():
    out=Path('archive-output');out.mkdir(exist_ok=True)
    outstanding={};known=set()
    for country in COUNTRIES:
        path=Path('pilot-input')/f'recovery-{country}-ios'/'research.sqlite'
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            report=audit(db,country,'ios')
            for row in report['outstanding']:
                _,app,_=row['context'].split(':')
                outstanding[(country,app)]=row['valid_reviews']
            known.update((country,app,rid) for app,rid in db.execute(f'SELECT app_id,id FROM reviews r WHERE {VALID_REVIEW}'))
    with closing(sqlite3.connect('pilot-prior/pilot-output/review_delta.sqlite')) as db:
        if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]: raise ValueError('Invalid diagnostic delta')
        retained=db.execute('SELECT count(*) FROM reviews').fetchone()[0]
        known.update(db.execute('SELECT country,app_id,id FROM reviews'))
    result=dict(doi=DOI,source=PAGE,license='CC BY 4.0 as declared on repository page',published='2025-09-15',
                baseline_outstanding=len(outstanding),prior_delta_rows=retained,live_completion_changed=False)
    with tempfile.TemporaryDirectory() as folder:
        archive=Path(folder)/'archive.zip'
        try:
            download(ARCHIVE,archive)
            result['sha256']=hashlib.file_digest(archive.open('rb'),'sha256').hexdigest()
            result.update(inspect(archive,outstanding,known))
            result['status']='audited'
        except (OSError,ValueError,zipfile.BadZipFile,UnicodeError,csv.Error) as exc:
            result.update(status='unavailable_or_unsupported',error_type=type(exc).__name__,http=getattr(exc,'code',None))
    (out/'report.json').write_text(json.dumps(result,indent=2))
    summary=['# Historical archive diagnostic','',f"Source: {PAGE} ({DOI})",f"Status: {result['status']}",f"Prior recovered rows retained: {retained}"]
    summary += [f"{k}: {v}" for k,v in result.get('counts',{}).items()]
    summary += [f"Unresolved tasks with potential historical additions: {result.get('matching_unresolved_tasks','unknown')}",
                'No source reviews redistributed; no live checkpoints changed.']
    (out/'summary.md').write_text('\n'.join(summary)+'\n')
    print('\n'.join(summary))

if __name__=='__main__': main()
