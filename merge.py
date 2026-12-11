import sqlite3,csv,re,os
from pathlib import Path
from collections import defaultdict
out=Path('results'); out.mkdir(exist_ok=True)
db=sqlite3.connect(out/'research.sqlite')
paths=sorted(Path('shards').rglob('research.sqlite'))
if not paths: raise SystemExit('No country databases available')
for path in paths:
    db.execute('ATTACH DATABASE ? AS shard',(str(path),))
    for table in ('apps','reviews','errors'):
        schema=db.execute("SELECT sql FROM shard.sqlite_master WHERE name=?",(table,)).fetchone()[0]
        db.execute(schema.replace('CREATE TABLE','CREATE TABLE IF NOT EXISTS',1) if 'IF NOT EXISTS' not in schema else schema)
        if table=='errors':
            db.execute('INSERT INTO errors SELECT * FROM shard.errors')
        else:
            db.execute(f'INSERT OR IGNORE INTO {table} SELECT * FROM shard.{table}')
    db.commit(); db.execute('DETACH DATABASE shard')
db.execute('CREATE TABLE distinct_errors AS SELECT DISTINCT * FROM errors')
db.execute('DELETE FROM errors'); db.execute('INSERT INTO errors SELECT * FROM distinct_errors'); db.execute('DROP TABLE distinct_errors')
db.execute('CREATE INDEX IF NOT EXISTS review_country_key ON reviews(platform,app_id,id,country)')
db.execute('CREATE TABLE unique_reviews AS SELECT platform,app_id,id,stars,body,source,country FROM reviews r WHERE country=(SELECT min(country) FROM reviews s WHERE s.platform=r.platform AND s.app_id=r.app_id AND s.id=r.id)')
db.execute('CREATE UNIQUE INDEX unique_review_key ON unique_reviews(platform,app_id,id)')

db.execute('CREATE TABLE unique_apps AS SELECT * FROM apps a WHERE country=(SELECT min(country) FROM apps b WHERE b.platform=a.platform AND b.id=a.id)')
patterns={
'feature_request':r'\b(i wish|please add|would like|should add|need a way|missing feature|feature request|why can.t|it would be nice)\b',
'explicit_payment_intent':r'\b(i.d pay|i would pay|willing to pay|happy to pay|take my money|i will pay)\b',
'payment_resistance':r'\b(too expensive|not worth|won.t pay|would never pay|overpriced|paywall|subscription)\b',
'refund_dispute':r'\b(refund|chargeback|charged twice|unauthorized charge|money back)\b',
'manual_workaround':r'\b(manually|workaround|spreadsheet|pen and paper|have to reenter|copy and paste)\b',
'reliability':r'\b(crash\w*|freeze\w*|bug\w*|broken|not working)\b',
'sync_connectivity':r'\b(sync\w*|disconnect\w*|bluetooth|connection failed)\b',
'search_organization':r'\b(search function|folders?|categor\w*|filter\w*|organize\w*)\b',
'scheduling':r'\b(reminders?|recurring|schedule\w*|shift\w*)\b',
'accessibility':r'\b(screen reader|voiceover|talkback|font size|accessibility)\b',
'offline':r'\b(offline|without internet|no connection)\b',
'support':r'\b(customer service|customer support|no response|contact support)\b'}
db.execute('CREATE TABLE signals(platform TEXT,app_id TEXT,review_id TEXT,stars INTEGER,signal TEXT,matched TEXT)')
for p,i,r,s,b in db.execute('SELECT platform,app_id,id,stars,body FROM unique_reviews').fetchall():
    for label,pattern in patterns.items():
        m=re.search(pattern,b or '',re.I)
        if m: db.execute('INSERT INTO signals VALUES(?,?,?,?,?,?)',(p,i,r,s,label,m.group()))
db.execute('CREATE TABLE themes AS SELECT signal,count(*) AS matching_reviews,sum(CASE WHEN stars<=3 THEN 1 ELSE 0 END) AS negative_reviews,count(DISTINCT platform||\':\'||app_id) AS distinct_apps FROM signals GROUP BY signal ORDER BY matching_reviews DESC')
db.commit()
for table in ['apps','reviews','errors','unique_apps','unique_reviews','signals','themes']:
    cur=db.execute('SELECT * FROM '+table)
    with (out/(table+'.csv')).open('w',newline='') as f:
        w=csv.writer(f); w.writerow([x[0] for x in cur.description]); w.writerows(cur)
lines=['# App Intel v1.0','Country databases received: '+str(len(paths)),'| Platform | Unique apps | Unique reviews | Negative reviews |','|---|---:|---:|---:|']
for p in ('ios','android'):
    a=db.execute('SELECT count(*) FROM unique_apps WHERE platform=?',(p,)).fetchone()[0]
    r,n=db.execute('SELECT count(*),coalesce(sum(stars<=3),0) FROM unique_reviews WHERE platform=?',(p,)).fetchone()
    lines.append(f'| {p} | {a} | {r} | {n} |')
lines+=['','Collection errors: '+str(db.execute('SELECT count(*) FROM errors').fetchone()[0]),'Signals are English keyword matches, not validated needs or purchase intent. Raw country observations retained; unique records use deterministic country selection.']
report='\n'.join(lines)+'\n'
(out/'summary.md').write_text(report)
if os.getenv('GITHUB_STEP_SUMMARY'):
    with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:f.write(report)
print(report)
countries=db.execute('SELECT count(DISTINCT country) FROM apps').fetchone()[0]
coverage=db.execute('SELECT country,platform,count(*) FROM apps GROUP BY country,platform').fetchall()
import json
statuses=[json.loads(p.read_text()) for p in Path('shards/recovery').rglob('status.json')]
reports=[]
for path in sorted(Path('shards/recovery').rglob('coverage.json')):
    data=json.loads(path.read_text())
    status_path=path.with_name('status.json')
    meta=json.loads(status_path.read_text()) if status_path.exists() else {}
    reports.append(dict(country=meta.get('country'),platform=meta.get('platform'),**data))
expected={(c,p) for c in 'us gb de fr ca au in br jp kr ng za'.split() for p in ('ios','android')}
received={(s.get('country'),s.get('platform')) for s in statuses}
report_keys={(s.get('country'),s.get('platform')) for s in reports}
audit={'missing_datasets':sorted(expected-received),'missing_reports':sorted(expected-report_keys),'missing_searches':sum(len(r.get('missing_searches',[])) for r in reports),'missing_reviews':sum(len(r.get('missing_reviews',[])) for r in reports),'reports':reports}
(out/'coverage.json').write_text(json.dumps(audit,indent=2))
status='fatal' if countries!=12 or len(coverage)!=24 or received!=expected else ('partial' if report_keys!=expected or audit['missing_searches'] or audit['missing_reviews'] or any(s['status']!='complete' for s in statuses) or os.getenv('COUNTRY_JOBS_RESULT') not in (None,'success') else 'complete')
(out/'status.json').write_text(json.dumps({'status':status,'countries':countries,'coverage':coverage,'recovery':statuses},indent=2))
print('Collection status:',status)
db.close()
if status=='fatal': raise SystemExit('Fatal collection or missing country coverage')
if status=='partial': raise SystemExit('Partial research; usable dataset preserved')
