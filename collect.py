import argparse, sqlite3, json, urllib.request, urllib.parse, time, re, csv, os
from datetime import datetime, timezone
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('--platform',choices=['both','ios','android'],default='both')
p.add_argument('--countries',default='us,gb')
p.add_argument('--limit',type=int,default=10)
p.add_argument('--reviews',type=int,default=20)
p.add_argument('--terms',default='productivity,utilities,finance,health,education,lifestyle,travel,shopping,food,home,caregiving,games,social,music,weather,calendar,reminders,notes,habit tracker,budget,expense tracker,refund tracker,subscriptions,receipt scanner,inventory,home maintenance,meal planner,grocery list,food expiry,fitness,sleep,meditation,medication reminder,pet care,parenting,childcare,elder care,shift work,time tracker,document scanner,screenshot organizer,photo organizer,language learning,transport,parking,car maintenance,energy bills,accessibility,personal safety,event planning')
a=p.parse_args()
root=Path('results'); root.mkdir(exist_ok=True)
db=sqlite3.connect(root/'research.sqlite')
db.executescript("""CREATE TABLE IF NOT EXISTS apps(platform TEXT,id TEXT,country TEXT,name TEXT,rating REAL,rating_count INTEGER,installs TEXT,source TEXT,observed TEXT,PRIMARY KEY(platform,id,country)); CREATE TABLE IF NOT EXISTS reviews(platform TEXT,app_id TEXT,country TEXT,id TEXT,stars INTEGER,body TEXT,source TEXT,PRIMARY KEY(platform,app_id,country,id)); CREATE TABLE IF NOT EXISTS errors(stage TEXT,context TEXT,message TEXT);""")
import google_play_scraper as gp
from safe_records import normalize_apps, normalize_reviews, install_safe_parser
from ios_pagination import pagination as ios_pagination, BLOCKED as IOS_BLOCKED, UNVERIFIED as IOS_UNVERIFIED, DUPLICATE as IOS_DUPLICATE, restore_cursor as restore_ios_cursor, recover_page as recover_ios_page, feed_entries as ios_feed_entries
from ios_sources import rss_urls, web_url, parse_web_page
from ios_recovery import init_rate, check_rate, record_limit, prepare_positions, SourceBlocked, reserve_web, remember_missing, next_due, update_web_pace
if a.platform in ('ios','both'): init_rate(db)
install_safe_parser()
import random, urllib.error, socket, logging, hashlib
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
started=time.monotonic()
scope=hashlib.sha256(json.dumps([a.limit,a.reviews,a.terms]).encode()).hexdigest()
db.execute('CREATE TABLE IF NOT EXISTS checkpoints(scope TEXT,stage TEXT,context TEXT,PRIMARY KEY(scope,stage,context))')
db.execute("CREATE TABLE IF NOT EXISTS task_status(scope TEXT,context TEXT,status TEXT,detail TEXT,PRIMARY KEY(scope,context))")
if os.getenv('STRICT_COVERAGE','0')=='1': db.execute("DELETE FROM checkpoints WHERE scope=? AND stage='reviews' AND context IN (SELECT a.platform||':'||a.id||':'||a.country FROM apps a WHERE (SELECT count(*) FROM reviews r WHERE r.platform=a.platform AND r.app_id=a.id AND r.country=a.country)<? AND NOT EXISTS (SELECT 1 FROM task_status s WHERE s.scope=? AND s.context=a.platform||':'||a.id||':'||a.country AND s.status IN ('EXHAUSTED','EXHAUSTED_WITH_REJECTIONS')))",(scope,a.reviews,scope))
db.execute("CREATE TABLE IF NOT EXISTS review_pages(scope TEXT,context TEXT,cursor TEXT,next_cursor TEXT,rejected INTEGER,terminal INTEGER,PRIMARY KEY(scope,context,cursor))")
db.commit()
initial_errors=db.execute('SELECT count(*) FROM errors').fetchone()[0]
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
def status_code(e):
    if isinstance(e,urllib.error.HTTPError): return e.code
    m=re.search(r'Status code (\d{3})',str(e),re.I)
    return int(m.group(1)) if m else None
db.execute('CREATE TABLE IF NOT EXISTS cooldowns(platform TEXT PRIMARY KEY,until REAL)')
row=db.execute("SELECT until FROM cooldowns WHERE platform='android'").fetchone()
android_blocked_until=row[0] if row else 0.0
class DeferredRateLimit(Exception): pass
def cooldown(e):
    global android_blocked_until
    db.execute('CREATE TABLE IF NOT EXISTS rate_strikes(platform TEXT PRIMARY KEY,n INTEGER)')
    row=db.execute("SELECT n FROM rate_strikes WHERE platform='android'").fetchone()
    n=(row[0] if row else 0)+1
    delay=min(3600,900*2**min(n-1,2))
    header=getattr(e,'headers',None)
    if header:
        value=header.get('Retry-After','')
        if value.isdigit(): delay=max(delay,int(value))
        elif value:
            from email.utils import parsedate_to_datetime
            try: delay=max(delay,parsedate_to_datetime(value).timestamp()-time.time())
            except (ValueError,TypeError,OverflowError): pass
    android_blocked_until=time.time()+delay+random.uniform(5,30)
    db.execute('INSERT OR REPLACE INTO rate_strikes VALUES(?,?)',('android',n))
    db.execute('INSERT OR REPLACE INTO cooldowns VALUES(?,?)',('android',android_blocked_until)); db.commit()
    logging.warning('Android rate limit: next permitted attempt in %.0f seconds',android_blocked_until-time.time())
def wait_android():
    delay=android_blocked_until-time.time()
    if delay<=0: return
    remaining=int(os.getenv('COLLECTION_BUDGET_SECONDS','2400'))-(time.monotonic()-started)
    if delay+30>=remaining:
        time.sleep(max(0,remaining-5))
        raise DeferredRateLimit('Cooldown exceeds remaining slice budget')
    logging.info('Waiting %.0f seconds for persisted Android cooldown',delay)
    time.sleep(delay)

def retry(fn,*args,**kwargs):
    for attempt in range(3):
        try: return fn(*args,**kwargs)
        except Exception as e:
            code=status_code(e)
            if code==429: raise
            if attempt==2 or (code not in (408,500,502,503,504) and not isinstance(e,(urllib.error.URLError,TimeoutError,ConnectionError,socket.timeout))) or (code is not None and code not in (408,500,502,503,504)): raise
            print('Retry',attempt+1,type(e).__name__,flush=True)
            time.sleep(4*2**attempt+random.random())
def android_search(term,country):
    # Smaller requests avoid some malformed result cards; local language is preferred.
    lang={'de':'de','fr':'fr','br':'pt','jp':'ja','kr':'ko'}.get(country,'en')
    global android_blocked_until
    wait_android()
    last=None
    for language,limit in dict.fromkeys([(lang,min(a.limit,30)),('en',min(a.limit,30)),(lang,min(a.limit,10)),('en',min(a.limit,5))]):
        try:
            rows=retry(gp.search,term,lang=language,country=country,n_hits=limit)
            if not isinstance(rows,list): raise ValueError('Unexpected search response')
            valid=normalize_apps(rows)
            if rows and not valid: raise ValueError('No valid app cards')
            if limit<a.limit:
                logging.warning('Reduced search coverage country=%s term=%s limit=%d',country,term,limit)
            return valid
        except Exception as e:
            if status_code(e)==429:
                cooldown(e)
                raise
            if not isinstance(e,(TypeError,ValueError,IndexError,KeyError,AttributeError)): raise
            last=e
            logging.warning('Android parser fallback country=%s term=%s lang=%s limit=%d error=%s',country,term,language,limit,type(e).__name__)
    raise last
def get(url):
    with urllib.request.urlopen(url,timeout=25) as r: return json.load(r)
def err(stage,ctx,e):
    global failed_tasks
    failed_tasks+=1
    db.execute('INSERT INTO errors VALUES(?,?,?)',(stage,ctx,str(e))); db.execute('INSERT OR REPLACE INTO task_status VALUES(?,?,?,?)',(scope,ctx,'DEFERRED' if status_code(e)==429 or isinstance(e,DeferredRateLimit) else 'FAILED',type(e).__name__+': '+str(e))); db.commit(); logging.error('stage=%s context=%s type=%s http=%s detail=%s',stage,ctx,type(e).__name__,status_code(e),e)
now=datetime.now(timezone.utc).isoformat()
for c in a.countries.split(','):
    for ti,term in enumerate(a.terms.split(','),1):
        progress('discovery',ti,len(a.terms.split(',')),c+':'+term)
        if expired(): paused=True; break
        try:
            if a.platform=='android' or done('ios search',c+':'+term): raise AlreadyDone()
            url='https://itunes.apple.com/search?'+urllib.parse.urlencode(dict(term=term,entity='software',country=c,limit=min(a.limit,200)))
            for x in retry(get,url).get('results',[]):
                db.execute('INSERT OR REPLACE INTO apps VALUES(?,?,?,?,?,?,?,?,?)',('ios',str(x['trackId']),c,x.get('trackName'),x.get('averageUserRating'),x.get('userRatingCount'),None,x.get('trackViewUrl'),now))
            mark('ios search',c+':'+term)
        except AlreadyDone: pass
        except Exception as e: err('ios search',c+':'+term,e)
        if a.platform=='ios': continue
        if time.time()<android_blocked_until and not done('android search',c+':'+term):
            try: wait_android()
            except DeferredRateLimit:
                failed_tasks+=1
                logging.warning('Android discovery deferred until %s',android_blocked_until)
                break
        if not done('android search',c+':'+term): time.sleep(float(os.getenv('ANDROID_SEARCH_INTERVAL','8')))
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
targets=db.execute('SELECT platform,id,country,source FROM apps WHERE ?=\'both\' OR platform=?',(a.platform,a.platform)).fetchall()
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import threading
rate_lock=threading.Lock()
next_request={'ios':0.0,'android':0.0}
interval={'ios':1.5,'android':1.5}
def paced(platform,fn,*args,**kwargs):
    with rate_lock:
        delay=max(0,next_request[platform]-time.monotonic())
        next_request[platform]=max(time.monotonic(),next_request[platform])+interval[platform]
    time.sleep(delay)
    try:
        result=retry(fn,*args,**kwargs)
        with rate_lock: interval[platform]=max(1.5,interval[platform]*0.98)
        return result
    except Exception as e:
        if status_code(e) in (429,503):
            with rate_lock:
                interval[platform]=min(30,interval[platform]*2)
                next_request[platform]=max(next_request[platform],time.monotonic()+interval[platform])
            logging.warning('Rate backoff platform=%s interval=%.1f',platform,interval[platform])
        raise
# Source-specific durable rate limits, shared across collection slices.
ios_run_id=os.getenv('GITHUB_RUN_ID','local')+':'+os.getenv('GITHUB_RUN_ATTEMPT','1')
ios_web_cap=None  # Collection time and source availability, not a request-count cap.
def apple_request(country,source,fn,url):
    check_rate(root/'research.sqlite',country,source)
    def guarded(address):
        check_rate(root/'research.sqlite',country,source)
        if source=='web':
            delay=reserve_web(root/'research.sqlite',country,ios_run_id,address)
            if delay: time.sleep(delay)
            check_rate(root/'research.sqlite',country,source)
        return fn(address)
    try:
        return paced('ios',guarded,url)
    except Exception as exc:
        code=status_code(exc)
        if code in (401,403,429):
            headers=getattr(exc,'headers',None)
            state=record_limit(root/'research.sqlite',country,source,code,headers.get('Retry-After') if headers else None)
            if source=='web': update_web_pace(root/'research.sqlite',country,False,limited=True)
            logging.warning('Apple persisted source limit country=%s source=%s http=%s state=%s',country,source,code,state)
            raise SourceBlocked(state) from exc
        raise

def fetch_web_reviews(url):
    request=urllib.request.Request(url,headers={'Accept':'application/json','Origin':'https://apps.apple.com','Referer':'https://apps.apple.com/','User-Agent':'AppIntel/1.0'})
    with urllib.request.urlopen(request,timeout=25) as response: return json.load(response)

def website_page(target,cursor,offset):
    platform,i,c,source=target
    cursor='web:'+str(offset)
    if expired(): return [],cursor,'WEB_RATE_DEFERRED',0,False
    url=web_url(c,i,offset)
    try:
        payload=apple_request(c,'web',fetch_web_reviews,url)
        records,nxt,terminal,rejected=parse_web_page(payload,c,i,offset)
        spacing=update_web_pace(root/'research.sqlite',c,bool(records) and not rejected)
        logging.info('Apple adaptive web spacing country=%s seconds=%.2f',c,spacing)
        logging.warning('Apple website fallback context=%s offset=%d rows=%d next=%s terminal=%s',':'.join(target[:3]),offset,len(records),nxt,terminal)
        return [(platform,i,c,rid,stars,body,url) for rid,stars,body in records],cursor,nxt,rejected,terminal
    except SourceBlocked as exc:
        return [],cursor,exc.state,0,False
    except Exception as exc:
        code=status_code(exc)
        logging.warning('Apple website fallback unavailable context=%s http=%s type=%s',':'.join(target[:3]),code,type(exc).__name__)
        update_web_pace(root/'research.sqlite',c,False)
        if code==404: remember_missing(root/'research.sqlite',url)
        return [],cursor,'WEB_NOT_FOUND' if code==404 else 'WEB_SOURCE_UNAVAILABLE',0,False

def fetch_reviews(target):
    platform,i,c,source=target
    ctx=':'.join(target[:3])
    # One page per worker invocation; the main thread commits rows and cursor together.
    cursor=page_cursors.get(ctx)
    rows=[]; rejected=0
    if platform=='ios':
        if cursor and cursor.startswith('web:'): return website_page(target,cursor,int(cursor.split(':',1)[1]))
        page=int(cursor or '1')
        url=f'https://itunes.apple.com/{c}/rss/customerreviews/page={page}/id={i}/sortby=mostrecent/json'
        attempts_by_page={}; actual_urls={}
        def fetch_apple(page_number):
            variants=rss_urls(c,i,page_number)
            index=attempts_by_page.get(page_number,0)
            request_url=variants[min(index,len(variants)-1)]
            attempts_by_page[page_number]=index+1
            payload=apple_request(c,'rss',get,request_url)
            if not isinstance(payload,dict) or not isinstance(payload.get('feed'),dict): raise ValueError('Invalid Apple feed envelope')
            actual_urls[page_number]=request_url
            return payload['feed']
        try:
            feed,next_cursor,terminal,evidence=recover_ios_page(fetch_apple,page,i,c,can_retry=lambda:not expired(),pause=lambda:time.sleep(2))
        except SourceBlocked as exc:
            return [],cursor,exc.state,0,False
        logging.info('Apple page context=%s page=%d terminal=%s next=%s evidence=%s',ctx,page,terminal,next_cursor,json.dumps(evidence))
        entries=ios_feed_entries(feed)
        # One additional established RSS spelling before switching source.
        if next_cursor in IOS_BLOCKED and not entries and page==1 and not expired():
            try: feed=fetch_apple(page)
            except SourceBlocked as exc: return [],cursor,exc.state,0,False
            entries=ios_feed_entries(feed)
            next_cursor,terminal=ios_pagination(feed,page,i,c,bool(entries))
        if next_cursor in IOS_BLOCKED and not entries and not expired():
            return website_page(target,cursor,0)
        url=actual_urls.get(page,url)
        for x in entries:
            if isinstance(x,dict) and 'im:rating' not in x and 'im:name' in x: continue
            try:
                rid=x['id']['label']; stars=int(x['im:rating']['label']); body=x['content']['label']
                if not isinstance(rid,str) or not rid or not isinstance(body,str) or not 1<=stars<=5: raise ValueError()
                rows.append((platform,i,c,rid,stars,body,url))
            except (TypeError,KeyError,ValueError,AttributeError): rejected+=1
        # Never mark a nonempty advertised last page terminal if all records were malformed.
        if terminal and rejected and not rows:
            terminal=False; next_cursor=IOS_UNVERIFIED

    else:
        if hasattr(gp,'review_page'):
            data,next_cursor=paced(platform,gp.review_page,i,lang='en',country=c,token=cursor,count=50)
            terminal=next_cursor is None
        else:
            data,next_cursor=paced(platform,gp.reviews,i,lang='en',country=c,sort=gp.Sort.NEWEST,count=a.reviews)
            terminal=False
        valid=normalize_reviews(data) if data else []
        rejected=len(data)-len(valid)
        rows=[(platform,i,c,x['reviewId'],x['score'],x['content'],source) for x in valid]
    return rows,cursor,next_cursor,rejected,terminal
# Preserve all existing review/page history, including older blocked rows.
db.execute("CREATE TABLE IF NOT EXISTS recovery_migrations(scope TEXT,name TEXT,PRIMARY KEY(scope,name))")
db.execute("CREATE TABLE IF NOT EXISTS ios_page_signatures(scope TEXT,context TEXT,signature TEXT,PRIMARY KEY(scope,context,signature))")
retry_positions={}
if a.platform in ('ios','both'):
    reopened=prepare_positions(db,scope,ios_run_id,ios_web_cap)
    retry_positions={ctx:cursor or None for ctx,cursor in db.execute("SELECT context,cursor FROM ios_resume_positions WHERE scope=?",(scope,))}
    logging.warning('Apple cursor-preserving recovery: reopened %d tasks, pending overrides=%d',reopened,len(retry_positions))
page_cursors={}
for ctx,cur,nxt,terminal in db.execute("SELECT context,cursor,next_cursor,terminal FROM review_pages WHERE scope=? ORDER BY rowid",(scope,)):
    page_cursors[ctx]=restore_ios_cursor([(cur,nxt,terminal)]) if ctx.startswith('ios:') else nxt
page_cursors.update(retry_positions)
# Repair terminal checkpoints from persisted evidence, without fetching again.
for ctx,terminal,bad in db.execute("SELECT context, max(terminal), sum(rejected) FROM review_pages WHERE scope=? GROUP BY context",(scope,)).fetchall():
    if terminal and not done('reviews',ctx):
        state='EXHAUSTED_WITH_REJECTIONS' if bad else 'EXHAUSTED'
        db.execute('INSERT OR REPLACE INTO task_status VALUES(?,?,?,?)',(scope,ctx,state,f'Persisted terminal page; rejected={bad}'))
        mark('reviews',ctx)
# Previously collected full targets need no network requests.
for t in targets:
    ctx=':'.join(t[:3])
    if not done('reviews',ctx) and db.execute('SELECT count(*) FROM reviews WHERE platform=? AND app_id=? AND country=?',t[:3]).fetchone()[0]>=a.reviews:
        db.execute('INSERT OR REPLACE INTO task_status VALUES(?,?,?,?)',(scope,ctx,'COMPLETE','Existing target met'))
        mark('reviews',ctx)
pending=[t for t in targets if not done('reviews',':'.join(t[:3])) and not (t[0]=='ios' and page_cursors.get(':'.join(t[:3])) in IOS_BLOCKED)]
# If no runnable tasks remain, wait only within the existing slice budget.
# A future slice can resume once the persisted cooldown expires.
if a.platform=='ios' and not pending:
    due=next_due(db,scope,ios_run_id,ios_web_cap)
    remaining=int(os.getenv('COLLECTION_BUDGET_SECONDS','2400'))-(time.monotonic()-started)
    if due is not None and remaining>10:
        delay=max(0,due-time.time())
        sleep_for=min(delay,max(0,remaining-8))
        if sleep_for>0:
            logging.warning('Apple scheduler waiting %.0fs for persisted cooldown',sleep_for)
            db.commit()
            time.sleep(sleep_for)
        if not expired():
            reopened=prepare_positions(db,scope,ios_run_id,ios_web_cap)
            retry_positions={ctx:cursor or None for ctx,cursor in db.execute("SELECT context,cursor FROM ios_resume_positions WHERE scope=?",(scope,))}
            page_cursors.update(retry_positions)
            pending=[t for t in targets if not done('reviews',':'.join(t[:3])) and page_cursors.get(':'.join(t[:3])) not in IOS_BLOCKED]
            logging.warning('Apple cooldown scheduler reopened %d tasks',reopened)
logging.warning('Recovery startup platform=%s targets=%d actionable=%d blocked_ios=%d',a.platform,len(targets),len(pending),sum(t[0]=='ios' and page_cursors.get(':'.join(t[:3])) in IOS_BLOCKED for t in targets))
if a.platform!='ios' and time.time()<android_blocked_until:
    try: wait_android()
    except DeferredRateLimit: pass
if a.platform!='ios' and time.time()<android_blocked_until:
    deferred=sum(t[0]=='android' for t in pending)
    failed_tasks+=deferred
    pending=[t for t in pending if t[0]!='android']
total=len(pending)
finished=0
review_started=time.monotonic()
from collections import deque
queue=deque(pending)
workers=max(1,min(5,int(os.getenv('REVIEW_WORKERS','3'))))
with ThreadPoolExecutor(max_workers=workers) as pool:
    active={}
    def submit():
        if expired() or (a.platform=='android' and time.time()<android_blocked_until): return
        t=queue.popleft() if queue else None
        if t is not None: active[pool.submit(fetch_reviews,t)]=t
    for _ in range(workers): submit()
    while active:
        ready,_=wait(active,return_when=FIRST_COMPLETED)
        for future in ready:
            t=active.pop(future)
            ctx=':'.join(t[:3])
            try:
                rows,cursor,next_cursor,rejected,terminal=future.result()
                key=cursor or ''
                repeated=next_cursor is not None and (t[0]!='ios' or next_cursor not in IOS_BLOCKED) and (next_cursor==cursor or db.execute('SELECT 1 FROM review_pages WHERE scope=? AND context=? AND cursor=?',(scope,ctx,next_cursor)).fetchone())
                if repeated:
                    if t[0]=='ios': next_cursor=IOS_UNVERIFIED
                    else: raise ValueError('Repeated review cursor')
                if t[0]=='ios' and rows:
                    signature=hashlib.sha256(json.dumps(['web' if 'apps.apple.com/api/' in rows[0][6] else 'rss',sorted({r[3] for r in rows})]).encode()).hexdigest()
                    seen=db.execute('SELECT 1 FROM ios_page_signatures WHERE scope=? AND context=? AND signature=?',(scope,ctx,signature)).fetchone()
                    if seen and ctx not in retry_positions and not terminal and next_cursor not in IOS_BLOCKED: next_cursor=IOS_DUPLICATE
                    db.execute('INSERT OR IGNORE INTO ios_page_signatures VALUES(?,?,?)',(scope,ctx,signature))
                before=db.execute('SELECT count(*) FROM reviews WHERE platform=? AND app_id=? AND country=?',t[:3]).fetchone()[0]
                db.executemany('INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?,?,?)',rows)
                count=db.execute('SELECT count(*) FROM reviews WHERE platform=? AND app_id=? AND country=?',t[:3]).fetchone()[0]
                db.execute('INSERT OR REPLACE INTO review_pages VALUES(?,?,?,?,?,?)',(scope,ctx,key,next_cursor,rejected,int(terminal)))
                page_cursors[ctx]=next_cursor
                if t[0]=='ios' and ctx in retry_positions:
                    db.execute("DELETE FROM ios_resume_positions WHERE scope=? AND context=?",(scope,ctx))
                    retry_positions.pop(ctx,None)
                bad=db.execute('SELECT coalesce(sum(rejected),0) FROM review_pages WHERE scope=? AND context=?',(scope,ctx)).fetchone()[0]
                state='COMPLETE' if count>=a.reviews else ('EXHAUSTED_WITH_REJECTIONS' if terminal and bad else ('EXHAUSTED' if terminal else ('EMPTY_UNVERIFIED' if count==0 else 'PARTIAL')))
                if t[0]=='ios' and state not in ('COMPLETE','EXHAUSTED','EXHAUSTED_WITH_REJECTIONS') and next_cursor in IOS_BLOCKED: state=next_cursor
                if state=='PARTIAL' and next_cursor is not None and not expired(): queue.append(t)
                if state=='EMPTY_UNVERIFIED' and next_cursor is not None and not expired(): queue.append(t)
                if terminal and bad: logging.warning('Terminal feed contains rejected records context=%s rejected=%d',ctx,bad)
                db.execute('INSERT OR REPLACE INTO task_status VALUES(?,?,?,?)',(scope,ctx,state,f'{count}/{a.reviews} unique reviews'))
                if state in ('COMPLETE','EXHAUSTED','EXHAUSTED_WITH_REJECTIONS') or os.getenv('STRICT_COVERAGE','0')!='1': mark('reviews',ctx)
                else:
                    failed_tasks+=1
                    logging.warning('coverage=%s context=%s count=%d target=%d',state,ctx,count,a.reviews)
                    db.commit()
            except Exception as e:
                err('reviews',ctx,e)
                if t[0]=='android' and status_code(e)==429:
                    cooldown(e)
            finished+=1
            if finished==1 or finished%10==0:
                elapsed=max(1,time.monotonic()-review_started)
                logging.info('review attempts=%d/%d throughput=%.2f apps/min estimated_remaining_seconds=%.0f',finished,total,finished*60/elapsed,(total-finished)*elapsed/finished)
                progress('reviews',len(targets)-total+finished,len(targets),t[2])
            submit()
if finished<total: paused=True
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
    if a.platform in ('both',platform): ok=ok and apps>0 and reviews>0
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
missing_searches=[p+':'+country+':'+term for p in ('ios','android') if a.platform in ('both',p) for country in a.countries.split(',') for term in a.terms.split(',') if not done(p+' search',country+':'+term)]
missing_reviews=[ ':'.join(t[:3]) for t in targets if not done('reviews',':'.join(t[:3]))]
status='partial' if not ok or missing_searches or missing_reviews else 'complete'
blocked_ios=[ctx for ctx in missing_reviews if ctx.startswith('ios:') and page_cursors.get(ctx) in IOS_BLOCKED]
if a.platform=='ios' and missing_reviews and not missing_searches and len(blocked_ios)==len(missing_reviews):
    due=next_due(db,scope,ios_run_id,ios_web_cap)
    remaining_slices=max(0,10-int(os.getenv('IOS_SLICE_INDEX','10')))
    # Keep the workflow alive only for a cooldown expiring within its fixed budget.
    if due is not None and remaining_slices and due<=time.time()+remaining_slices*int(os.getenv('COLLECTION_BUDGET_SECONDS','900')):
        logging.warning('Apple deferred tasks eligible at %s; subsequent slices may resume',datetime.fromtimestamp(due,timezone.utc).isoformat())
    else:
        (root/'recovery_blocked.flag').touch()
        logging.warning('Remaining %d iOS tasks blocked; no eligible retry within remaining workflow budget',len(blocked_ios))
(root/'coverage.json').write_text(json.dumps({'missing_searches':missing_searches,'missing_reviews':missing_reviews,'blocked_ios':blocked_ios,'historical_errors':initial_errors,'current_errors':db.execute('SELECT count(*) FROM errors').fetchone()[0]-initial_errors,'rejected_records':db.execute('SELECT coalesce(sum(rejected),0) FROM review_pages WHERE scope=?',(scope,)).fetchone()[0],'task_status':db.execute('SELECT context,status,detail FROM task_status WHERE scope=?',(scope,)).fetchall()},indent=2))
logging.info('coverage status=%s missing_searches=%d missing_reviews=%d historical_errors=%d',status,len(missing_searches),len(missing_reviews),initial_errors)
(root/'status.json').write_text(json.dumps({'status':status,'platform':a.platform,'country':a.countries,'unfinished_attempts':failed_tasks}))
db.close()
if status=='partial': raise SystemExit(75)
if paused and a.platform!='ios': raise SystemExit('Time budget reached; checkpoint saved; rerun failed jobs to resume')
if failed_tasks and a.platform!='ios': raise SystemExit(f'{failed_tasks} unfinished tasks; rerun to retry')
if not ok: raise SystemExit('Incomplete collection: at least one store returned no apps or reviews')
