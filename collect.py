import argparse, sqlite3, json, urllib.request, urllib.parse, time, re, csv, os
from datetime import datetime, timezone
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('--countries',default='us,gb')
p.add_argument('--limit',type=int,default=10)
p.add_argument('--reviews',type=int,default=20)
p.add_argument('--terms',default='productivity,utilities,finance,health,education,lifestyle,travel,shopping,food,home,caregiving,games,social,music,weather,calendar,reminders,notes,habit tracker,budget,expense tracker,refund tracker,subscriptions,receipt scanner,inventory,home maintenance,meal planner,grocery list,food expiry,fitness,sleep,meditation,medication reminder,pet care,parenting,childcare,elder care,shift work,time tracker,document scanner,screenshot organizer,photo organizer,language learning,transport,parking,car maintenance,energy bills,accessibility,personal safety,event planning')
a=p.parse_args()
root=Path('results'); root.mkdir(exist_ok=True)
db=sqlite3.connect(root/'research.sqlite')
db.executescript("""CREATE TABLE IF NOT EXISTS apps(platform TEXT,id TEXT,country TEXT,name TEXT,rating REAL,rating_count INTEGER,installs TEXT,source TEXT,observed TEXT,PRIMARY KEY(platform,id,country)); CREATE TABLE IF NOT EXISTS reviews(platform TEXT,app_id TEXT,country TEXT,id TEXT,stars INTEGER,body TEXT,source TEXT,PRIMARY KEY(platform,app_id,country,id)); CREATE TABLE IF NOT EXISTS errors(stage TEXT,context TEXT,message TEXT);""")
import google_play_scraper as gp
import random, urllib.error, socket, logging, hashlib
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
started=time.monotonic()
scope=hashlib.sha256(json.dumps([a.limit,a.reviews,a.terms]).encode()).hexdigest()
db.execute('CREATE TABLE IF NOT EXISTS checkpoints(scope TEXT,stage TEXT,context TEXT,PRIMARY KEY(scope,stage,context))')
db.commit()
class AlreadyDone(Exception): pass
def done(stage,context):
    return db.execute('SELECT 1 FROM checkpoints WHERE scope=? AND stage=? AND context=?',(scope,stage,context)).fetchone() is not None
def mark(stage,context):
    db.execute('INSERT OR IGNORE INTO checkpoints VALUES(?,?,?)',(scope,stage,context)); db.commit()
def expired():
    return time.monotonic()-started >= int(os.getenv('COLLECTION_BUDGET_SECONDS','2400'))
paused=False
failed_tasks=0
logging.info('resume checkpoints=%d',db.execute('SELECT count(*) FROM checkpoints WHERE scope=?',(scope,)).fetchone()[0])
def progress(stage,done,total,context=''):
    elapsed=time.monotonic()-started
    counts=[db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('apps','reviews','errors')]
    logging.info('stage=%s progress=%d/%d context=%s apps=%d reviews=%d errors=%d elapsed=%.1fs',stage,done,total,context,*counts,elapsed)
    if stage=='reviews':
        remaining=db.execute("SELECT count(*) FROM apps a WHERE NOT EXISTS (SELECT 1 FROM checkpoints k WHERE k.scope=? AND k.stage='reviews' AND k.context=a.platform||':'||a.id||':'||a.country)",(scope,)).fetchone()[0]
        logging.info('review tasks remaining=%d',remaining)
    db.commit()
def retry(fn,*args,**kwargs):
    for attempt in range(3):
        try: return fn(*args,**kwargs)
        except Exception as e:
            if attempt==2 or not isinstance(e,(urllib.error.URLError,TimeoutError,ConnectionError,socket.timeout)) or (isinstance(e,urllib.error.HTTPError) and e.code not in (408,429,500,502,503,504)): raise
            print('Retry',attempt+1,type(e).__name__,flush=True)
            time.sleep(4*2**attempt+random.random())
def android_search(term,country):
    # Smaller requests avoid some malformed result cards; local language is preferred.
    lang={'de':'de','fr':'fr','br':'pt','jp':'ja','kr':'ko'}.get(country,'en')
    last=None
    for language,limit in dict.fromkeys([(lang,min(a.limit,30)),('en',min(a.limit,30)),(lang,min(a.limit,10)),('en',min(a.limit,5))]):
        try:
            rows=retry(gp.search,term,lang=language,country=country,n_hits=limit)
            if not isinstance(rows,list): raise ValueError('Unexpected search response')
            valid=[x for x in rows if isinstance(x,dict) and x.get('appId')]
            if rows and not valid: raise ValueError('No valid app cards')
            if limit<a.limit:
                logging.warning('Reduced search coverage country=%s term=%s limit=%d',country,term,limit)
            return valid
        except (TypeError,ValueError,IndexError,KeyError,AttributeError) as e:
            last=e
            logging.warning('Android parser fallback country=%s term=%s lang=%s limit=%d error=%s',country,term,language,limit,type(e).__name__)
    raise last
def get(url):
    with urllib.request.urlopen(url,timeout=25) as r: return json.load(r)
def err(stage,ctx,e):
    global failed_tasks
    failed_tasks+=1
    db.execute('INSERT INTO errors VALUES(?,?,?)',(stage,ctx,str(e))); db.commit(); print(stage,ctx,e,flush=True)
now=datetime.now(timezone.utc).isoformat()
for c in a.countries.split(','):
    for ti,term in enumerate(a.terms.split(','),1):
        progress('discovery',ti,len(a.terms.split(',')),c+':'+term)
        if expired(): paused=True; break
        try:
            if done('ios search',c+':'+term): raise AlreadyDone()
            url='https://itunes.apple.com/search?'+urllib.parse.urlencode(dict(term=term,entity='software',country=c,limit=min(a.limit,200)))
            for x in retry(get,url).get('results',[]):
                db.execute('INSERT OR REPLACE INTO apps VALUES(?,?,?,?,?,?,?,?,?)',('ios',str(x['trackId']),c,x.get('trackName'),x.get('averageUserRating'),x.get('userRatingCount'),None,x.get('trackViewUrl'),now))
            mark('ios search',c+':'+term)
        except AlreadyDone: pass
        except Exception as e: err('ios search',c+':'+term,e)
        if not done('android search',c+':'+term): time.sleep(3)
        try:
            if done('android search',c+':'+term): raise AlreadyDone()
            for x in android_search(term,c):
                i=x.get('appId')
                if not i: continue
                db.execute('INSERT OR REPLACE INTO apps VALUES(?,?,?,?,?,?,?,?,?)',('android',i,c,x.get('title'),x.get('score'),x.get('ratings'),x.get('installs'),'https://play.google.com/store/apps/details?id='+i,now))
            mark('android search',c+':'+term)
        except AlreadyDone: pass
        except Exception as e: err('android search',c+':'+term,e)
        time.sleep(0.5)
    if paused: break
targets=db.execute('SELECT platform,id,country,source FROM apps').fetchall()
for idx,(platform,i,c,source) in enumerate(targets,1):
    if expired(): paused=True; break
    if done('reviews',platform+':'+i+':'+c): continue
    if idx==1 or idx%10==0: progress('reviews',idx,len(targets),platform+':'+c)
    try:
        if platform=='ios':
            n=0
            for page in range(1,min(10,(a.reviews+49)//50)+1):
                url=f'https://itunes.apple.com/{c}/rss/customerreviews/page={page}/id={i}/sortby=mostrecent/json'
                entries=retry(get,url).get('feed',{}).get('entry',[])
                if isinstance(entries,dict): entries=[entries]
                if not isinstance(entries,list): entries=[]
                for x in entries:
                    if not isinstance(x,dict): continue
                    if 'im:rating' not in x or n>=a.reviews: continue
                    if any(not isinstance(x.get(k),dict) or 'label' not in x[k] for k in ('id','im:rating','content')): continue
                    db.execute('INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?,?,?)',(platform,i,c,x['id']['label'],int(x['im:rating']['label']),x['content']['label'],url)); n+=1
                time.sleep(1)
        else:
            rows,_=retry(gp.reviews,i,lang='en',country=c,sort=gp.Sort.NEWEST,count=a.reviews)
            for x in rows:
                db.execute('INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?,?,?)',(platform,i,c,x['reviewId'],x['score'],x['content'],source))
        mark('reviews',platform+':'+i+':'+c)
    except Exception as e: err('reviews',platform+':'+i+':'+c,e)
    time.sleep(2)
progress('checkpoint',db.execute("SELECT count(*) FROM checkpoints WHERE scope=? AND stage='reviews'",(scope,)).fetchone()[0],len(targets))
patterns={'pricing':r'price|subscription|paywall|expensive','reliability':r'crash|freeze|bug|broken','workflow':r'workflow|too many steps|manual|tedious','organization':r'categor|folder|search|group','scheduling':r'schedule|reminder|shift','feature request':r'\b(wish|please add|would like|should add|missing)\b','support':r'support|contact.*developer'}
with (root/'themes.csv').open('w',newline='') as f:
    w=csv.writer(f); w.writerow(['theme','matching_low_rating_reviews','distinct_apps'])
    rows=db.execute('SELECT platform,app_id,body FROM reviews WHERE stars<=3 GROUP BY platform,app_id,id').fetchall()
    for k,v in patterns.items():
        hits=[(p,i) for p,i,b in rows if re.search(v,b or '',re.I)]
        w.writerow([k,len(hits),len(set(hits))])
summary=['# App research results','Live data only; no seed records. Keyword matches are exploratory, not validated opportunities.','| Platform | App-country records | Review-country records |','|---|---:|---:|']
ok=True
for platform in ['ios','android']:
    apps=db.execute('SELECT count(*) FROM apps WHERE platform=?',(platform,)).fetchone()[0]
    reviews=db.execute('SELECT count(*) FROM reviews WHERE platform=?',(platform,)).fetchone()[0]
    summary.append(f'| {platform} | {apps} | {reviews} |')
    ok=ok and apps>0 and reviews>0
for table in ['apps','reviews','errors']:
    cur=db.execute('SELECT * FROM '+table)
    with (root/(table+'.csv')).open('w',newline='') as f:
        w=csv.writer(f); w.writerow([x[0] for x in cur.description]); w.writerows(cur)
summary.append('Collection errors: '+str(db.execute('SELECT count(*) FROM errors').fetchone()[0]))
summary.append('Raw review text and SQLite are included in downloadable public-repository workflow artifacts; reviewer names are not collected.')
report='\n'.join(summary)+'\n'
(root/'summary.md').write_text(report)
if os.getenv('GITHUB_STEP_SUMMARY'):
    with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f: f.write(report)
print(report)
db.close()
if paused: raise SystemExit('Time budget reached; checkpoint saved; rerun failed jobs to resume')
if failed_tasks: raise SystemExit(f'{failed_tasks} unfinished tasks; rerun to retry')
if not ok: raise SystemExit('Incomplete collection: at least one store returned no apps or reviews')
