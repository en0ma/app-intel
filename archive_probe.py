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
PUBLIC_RECORD='https://data.mendeley.com/public-api/datasets/75g52mjmpf?version=2'
PUBLIC_FILES='https://data.mendeley.com/public-api/datasets/75g52mjmpf/files?folder_id=root&version=2'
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

def public_files(record):
    if not isinstance(record,dict) or str(record.get('version'))!='2':
        raise ValueError('Public metadata does not establish requested version 2')
    identity=record.get('doi')
    if isinstance(identity,dict): identity=identity.get('id')
    if identity and identity!=DOI: raise ValueError('Unexpected dataset DOI')
    entries=record.get('files')
    if not isinstance(entries,list) or not entries:
        raise ValueError('No public file metadata')
    result=[]
    for entry in entries:
        if not isinstance(entry,dict): raise ValueError('Invalid file metadata')
        details=entry.get('content_details') or {}
        name=entry.get('filename') or entry.get('name')
        if not isinstance(name,str) or not name: raise ValueError('Missing filename')
        suffix=Path(name).suffix.lower()
        item=dict(name=name,size=details.get('size') or entry.get('size'),format=suffix)
        if suffix in ('.csv','.zip'):
            link=details.get('download_url')
            if not isinstance(link,str): raise ValueError('No public download URL')
            parsed=urlsplit(link)
            if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('Invalid public download URL')
            item['url']=link
            item['sha256']=details.get('sha256_hash')
        result.append(item)
    return result

def download_public(path, metadata):
    request=Request(PUBLIC_RECORD,headers={'User-Agent':'AppIntel-Archive-Audit/1.0','Accept':'application/json'})
    with urlopen(request,timeout=30) as response:
        payload=json.loads(response.read(4*1024*1024+1))
    if not isinstance(payload,dict) or str(payload.get('version'))!='2':
        raise ValueError('Public metadata does not establish requested version 2')
    if not payload.get('files'):
        with urlopen(Request(PUBLIC_FILES,headers={'User-Agent':'AppIntel-Archive-Audit/1.0','Accept':'application/json'}),timeout=30) as response:
            listing=json.loads(response.read(4*1024*1024+1))
        if not isinstance(listing,list): raise ValueError('Unexpected public file listing format')
        payload=dict(payload,files=listing)
        metadata['manifest_source']=PUBLIC_FILES
    entries=public_files(payload)
    metadata['public_files']=[{k:v for k,v in item.items() if k not in ('url','sha256')} for item in entries]
    selected=[item for item in entries if 'url' in item]
    if not selected: raise ValueError('No CSV or ZIP files published in public metadata')
    consumed=0
    expanded=0
    with tempfile.TemporaryDirectory() as folder, zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as output:
        for index,item in enumerate(selected):
            size=item.get('size')
            if isinstance(size,(int,float)) and consumed+size>MAX_BYTES:
                raise ValueError('Archive exceeds diagnostic byte budget')
            target=Path(folder)/str(index)
            with urlopen(Request(item['url'],headers={'User-Agent':'AppIntel-Archive-Audit/1.0'}),timeout=45) as response:
                copy_bounded(response,target,MAX_BYTES-consumed)
            consumed+=target.stat().st_size
            if isinstance(size,int) and target.stat().st_size!=size:
                raise ValueError('Published file size mismatch')
            if item.get('sha256'):
                with target.open('rb') as stream:
                    if hashlib.file_digest(stream,'sha256').hexdigest().lower()!=str(item['sha256']).lower():
                        raise ValueError('Published file checksum mismatch')
            if item['format']=='.csv':
                expanded+=target.stat().st_size
                if expanded>MAX_BYTES*4: raise ValueError('Expanded archive too large')
                output.write(target,f'{index}/{Path(item["name"]).name}')
            else:
                with zipfile.ZipFile(target) as nested:
                    for member in nested.infolist():
                        if member.is_dir() or not member.filename.lower().endswith('.csv'): continue
                        expanded+=member.file_size
                        if expanded>MAX_BYTES*4: raise ValueError('Expanded archive too large')
                        with nested.open(member) as source, output.open(f'{index}/{member.filename}','w') as dest:
                            while block:=source.read(1024*1024): dest.write(block)
    metadata['downloaded_bytes']=consumed
def copy_bounded(source,path,limit=MAX_BYTES):
    size=0
    with path.open('wb') as out:
        while True:
            block=source.read(1024*1024)
            if not block: break
            size+=len(block)
            if size>limit: raise ValueError('Archive exceeds diagnostic byte budget')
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
            download_public(archive,result)
            with archive.open('rb') as stream: result['sha256']=hashlib.file_digest(stream,'sha256').hexdigest()
            result.update(inspect(archive,outstanding,known))
            result['status']='audited' if result['counts'].get('valid_exact_identity_rows',0) else 'no_verified_identity_rows'
        except (OSError,ValueError,zipfile.BadZipFile,UnicodeError,csv.Error) as exc:
            result.update(status='unavailable_or_unsupported',error_type=type(exc).__name__,http=getattr(exc,'code',None),detail=str(exc) if isinstance(exc,ValueError) else None)
    (out/'report.json').write_text(json.dumps(result,indent=2))
    summary=['# Historical archive diagnostic','',f"Source: {PAGE} ({DOI})",f"Status: {result['status']}",f"Prior recovered rows retained: {retained}"]
    summary += [f"{k}: {v}" for k,v in result.get('counts',{}).items()]
    summary += [f"Unresolved tasks with potential historical additions: {result.get('matching_unresolved_tasks','unknown')}",
                'No source reviews redistributed; no live checkpoints changed.']
    (out/'summary.md').write_text('\n'.join(summary)+'\n')
    print('\n'.join(summary))

if __name__=='__main__': main()
