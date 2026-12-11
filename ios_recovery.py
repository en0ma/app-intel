"""Durable Apple source cooldown and cursor recovery. Never discard valid page chains."""
import sqlite3
import time
from email.utils import parsedate_to_datetime

DEFERRED={'rss':'RSS_RATE_DEFERRED','web':'WEB_RATE_DEFERRED'}
DENIED={'rss':'RSS_ACCESS_DENIED','web':'WEB_ACCESS_DENIED'}
BUDGET='WEB_BUDGET_DEFERRED'
LEGACY_RETRY={'EMPTY_FEED_UNVERIFIED','WEB_SOURCE_UNAVAILABLE','PAGINATION_UNVERIFIED'}

class SourceBlocked(Exception):
    def __init__(self,state):
        super().__init__(state); self.state=state

def init_rate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ios_source_limits(
      country TEXT,source TEXT,until REAL,strikes INTEGER,denied INTEGER,
      PRIMARY KEY(country,source))""")
    db.execute("""CREATE TABLE IF NOT EXISTS ios_web_budget(
      country TEXT,run_id TEXT,requests INTEGER,last_request REAL,PRIMARY KEY(country,run_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS ios_web_missing(
      url TEXT PRIMARY KEY,observed REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS ios_web_pacing(
      country TEXT PRIMARY KEY,spacing REAL,success_streak INTEGER)""")
    db.commit()

def reserve_web(path,country,run_id,url,cap=None,spacing=None,now=None):
    """Reserve an actual HTTP attempt, including retries. Return required delay."""
    now=time.time() if now is None else now
    with sqlite3.connect(path,timeout=30) as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM ios_web_missing WHERE url=?",(url,)).fetchone():
            raise SourceBlocked('WEB_NOT_FOUND')
        row=db.execute("SELECT requests,last_request FROM ios_web_budget WHERE country=? AND run_id=?",(country,run_id)).fetchone()
        count,last=row if row else (0,0)
        if cap is not None and count>=cap: raise SourceBlocked(BUDGET)
        pace=db.execute("SELECT spacing FROM ios_web_pacing WHERE country=?",(country,)).fetchone()
        spacing=spacing if spacing is not None else (pace[0] if pace else 12.0)
        previous=db.execute("SELECT max(last_request) FROM ios_web_budget WHERE country=?",(country,)).fetchone()[0]
        delay=max(0,previous+spacing-now) if previous is not None else 0
        db.execute("INSERT OR REPLACE INTO ios_web_budget VALUES(?,?,?,?)",(country,run_id,count+1,now+delay))
    return delay

def update_web_pace(path,country,success,limited=False):
    """Only validated nonempty review pages build the success streak."""
    with sqlite3.connect(path,timeout=30) as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("SELECT spacing,success_streak FROM ios_web_pacing WHERE country=?",(country,)).fetchone()
        spacing,streak=row if row else (12.0,0)
        if limited:
            spacing=min(120.0,max(12.0,spacing*2))
            streak=0
        elif success:
            streak+=1
            if streak>=10:
                spacing=max(5.0,spacing*0.9)
                streak=0
        else:
            streak=0
        db.execute("INSERT OR REPLACE INTO ios_web_pacing VALUES(?,?,?)",(country,spacing,streak))
    return spacing

def remember_missing(path,url):
    with sqlite3.connect(path,timeout=30) as db:
        db.execute("INSERT OR IGNORE INTO ios_web_missing VALUES(?,?)",(url,time.time()))

def eligible_at(db,country,state,run_id,cap=None,now=None):
    """Return the next eligible time, or None for unavailable/budget-spent sources."""
    now=time.time() if now is None else now
    source=next((k for k,v in DEFERRED.items() if v==state),None)
    if state==BUDGET: source='web'
    if source is None: return None
    if source=='web':
        row=db.execute("SELECT requests FROM ios_web_budget WHERE country=? AND run_id=?",(country,run_id)).fetchone()
        if cap is not None and row and row[0]>=cap: return None
    row=db.execute("SELECT until,denied FROM ios_source_limits WHERE country=? AND source=?",(country,source)).fetchone()
    if row and row[1]: return None
    return max(now,row[0]) if row else now

def check_rate(path,country,source,now=None):
    now=time.time() if now is None else now
    with sqlite3.connect(path,timeout=30) as db:
        row=db.execute("SELECT until,denied FROM ios_source_limits WHERE country=? AND source=?",(country,source)).fetchone()
    if row and row[1]: raise SourceBlocked(DENIED[source])
    if row and row[0]>now: raise SourceBlocked(DEFERRED[source])

def record_limit(path,country,source,code,retry_after=None,now=None):
    now=time.time() if now is None else now
    if code not in (401,403,429): return
    with sqlite3.connect(path,timeout=30) as db:
        db.execute('BEGIN IMMEDIATE')
        old=db.execute("SELECT until,strikes,denied FROM ios_source_limits WHERE country=? AND source=?",(country,source)).fetchone()
        strikes=(old[1] if old else 0)+1
        denied=int(code in (401,403) or bool(old and old[2]))
        delay=min(14400,1800*2**min(strikes-1,3))
        if retry_after:
            try: delay=max(delay,int(retry_after))
            except (ValueError,TypeError):
                try: delay=max(delay,parsedate_to_datetime(retry_after).timestamp()-now)
                except (ValueError,TypeError,OverflowError): pass
        until=max(now+delay,old[0] if old else 0)
        db.execute("INSERT OR REPLACE INTO ios_source_limits VALUES(?,?,?,?,?)",(country,source,until,strikes,denied))
    return DENIED[source] if denied else DEFERRED[source]

def prepare_positions(db,scope,run_id,cap=None,now=None):
    """Retain prior chains. Persist overrides until a page is committed."""
    db.execute("""CREATE TABLE IF NOT EXISTS ios_resume_positions(
      scope TEXT,context TEXT,cursor TEXT,PRIMARY KEY(scope,context))""")
    db.execute("CREATE TABLE IF NOT EXISTS ios_retired_pages(scope TEXT,context TEXT,cursor TEXT,next_cursor TEXT,rejected INTEGER,terminal INTEGER,migration TEXT)")
    migration='ios-resume-v5'
    first=not db.execute("SELECT 1 FROM recovery_migrations WHERE scope=? AND name=?",(scope,migration)).fetchone()
    now=time.time() if now is None else now
    allowed=(LEGACY_RETRY if first else set())|set(DEFERRED.values())|{BUDGET}
    count=0
    if allowed:
        rows=db.execute("""SELECT p.context,p.cursor,p.next_cursor FROM review_pages p
            WHERE p.scope=? AND p.context LIKE 'ios:%' AND p.terminal=0
            AND p.rowid=(SELECT max(q.rowid) FROM review_pages q WHERE q.scope=p.scope AND q.context=p.context)
            AND NOT EXISTS (SELECT 1 FROM checkpoints k WHERE k.scope=p.scope AND k.stage='reviews' AND k.context=p.context)""",(scope,)).fetchall()
        for ctx,cursor,state in rows:
            if state not in allowed: continue
            if state in set(DEFERRED.values())|{BUDGET}:
                due=eligible_at(db,ctx.rsplit(':',1)[-1],state,run_id,cap,now)
                if due is None or due>now: continue
            # Old web fallback rows sometimes used the RSS cursor. Retrying that
            # RSS page is safer than inventing a website offset.
            inserted=db.execute("INSERT OR IGNORE INTO ios_resume_positions VALUES(?,?,?)",(scope,ctx,cursor or '')).rowcount
            if not inserted: continue
            db.execute("INSERT INTO ios_retired_pages SELECT scope,context,cursor,next_cursor,rejected,terminal,? FROM review_pages WHERE scope=? AND context=? AND cursor=?",(migration,scope,ctx,cursor))
            count+=1
    db.execute("INSERT OR IGNORE INTO recovery_migrations VALUES(?,?)",(scope,migration))
    db.commit()
    return count

def next_due(db,scope,run_id,cap=None,now=None):
    now=time.time() if now is None else now
    due=[]
    for ctx,state in db.execute("""SELECT p.context,p.next_cursor FROM review_pages p
      WHERE p.scope=? AND p.context LIKE 'ios:%' AND p.terminal=0
      AND p.rowid=(SELECT max(q.rowid) FROM review_pages q WHERE q.scope=p.scope AND q.context=p.context)
      AND NOT EXISTS (SELECT 1 FROM checkpoints k WHERE k.scope=p.scope AND k.stage='reviews' AND k.context=p.context)""",(scope,)):
        value=eligible_at(db,ctx.rsplit(':',1)[-1],state,run_id,cap,now)
        if value is not None: due.append(value)
    return min(due) if due else None
