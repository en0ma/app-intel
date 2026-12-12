"""Apple RSS pagination: use explicit links, never turn a limit into a restart."""
import re
from urllib.parse import urlsplit

LIMIT = 'PAGE_LIMIT'
UNVERIFIED = 'PAGINATION_UNVERIFIED'
DUPLICATE = 'DUPLICATE_PAGE'
EMPTY = 'EMPTY_FEED_UNVERIFIED'
WEB_UNAVAILABLE = 'WEB_SOURCE_UNAVAILABLE'
BLOCKED = {LIMIT, UNVERIFIED, DUPLICATE, EMPTY, WEB_UNAVAILABLE, 'WEB_NOT_FOUND', 'RSS_RATE_DEFERRED', 'WEB_RATE_DEFERRED', 'RSS_ACCESS_DENIED', 'WEB_ACCESS_DENIED', 'WEB_BUDGET_DEFERRED'}

def link_page(href, app_id, country):
    if not isinstance(href,str): return None
    try: u=urlsplit(href)
    except ValueError: return None
    if u.scheme not in ('http','https') or u.hostname not in ('itunes.apple.com','apps.apple.com'): return None
    if u.username or u.password: return None
    parts=u.path.strip('/').split('/')
    if not parts or parts[0].lower()!=country.lower() or 'customerreviews' not in [part.lower() for part in parts] or 'id='+str(app_id) not in parts: return None
    pages=[re.fullmatch(r'page=(\d+)',p) for p in parts]
    pages=[int(m.group(1)) for m in pages if m]
    return pages[0] if len(pages)==1 and pages[0]>=1 else None

def pagination(feed,page,app_id,country,has_entries,limit=10):
    links=feed.get('link',[])
    if isinstance(links,dict): links=[links]
    if not isinstance(links,list): return UNVERIFIED,False
    rels={}
    for link in links:
        attrs=link.get('attributes',{}) if isinstance(link,dict) else {}
        if not isinstance(attrs,dict): continue
        rel=attrs.get('rel')
        if rel in ('self','first','last','next'):
            value=link_page(attrs.get('href'),app_id,country)
            if value is None or (rel in rels and rels[rel]!=value): return UNVERIFIED,False
            rels[rel]=value
    last=rels.get('last'); nxt=rels.get('next'); current=rels.get('self')
    if current is not None and current!=page: return UNVERIFIED,False
    if last is not None:
        if page==last and (nxt is None or nxt==page):
            return (None,True) if has_entries and current==page else (UNVERIFIED,False)
        # Apple actually advertises next=current+1 on the last nonempty page.
        # Require confirmation instead of either trusting or rejecting the contradiction.
        if page==last and nxt==page+1 and current==page and has_entries and rels.get('first')==1:
            return (str(nxt),False) if nxt<=limit else (LIMIT,False)
        if page>last or (nxt is not None and nxt>last): return UNVERIFIED,False
    if nxt is not None and nxt>page:
        return (str(nxt),False) if nxt<=limit else (LIMIT,False)
    if last is not None and page<last:
        return (str(page+1),False) if page<limit else (LIMIT,False)
    # A valid self link alone does not prove a complete feed. Do not invent exhaustion.
    return UNVERIFIED,False

def restore_cursor(rows):
    """Rows in insertion order: reject a nonterminal null cursor from legacy code."""
    if not rows: return None
    cursor, nxt, terminal=rows[-1]
    return nxt if nxt is not None or terminal else UNVERIFIED

def feed_entries(feed):
    entries=feed.get('entry',[])
    if isinstance(entries,dict): entries=[entries]
    if not isinstance(entries,list): raise ValueError('Unexpected Apple entries')
    return entries

def has_reviews(feed):
    return any(isinstance(x,dict) and 'im:rating' in x for x in feed_entries(feed))

def empty_signature(feed,page,app_id,country):
    """Match observed HTTP-200 empty feed metadata, not proof of zero store reviews."""
    if feed_entries(feed): return False
    links=feed.get('link',[])
    if not isinstance(links,list): return False
    rels={}
    for link in links:
        attrs=link.get('attributes',{}) if isinstance(link,dict) else {}
        if isinstance(attrs,dict):
            rel=attrs.get('rel')
            if rel in ('self','first','last','next','previous'):
                if rel in rels: return False
                rels[rel]=attrs.get('href')
    return (link_page(rels.get('self'),app_id,country)==page
            and all(rels.get(rel)=='' for rel in ('first','last','next','previous')))

def last_next_conflict(feed,page,app_id,country):
    links=feed.get('link',[])
    if isinstance(links,dict): links=[links]
    if not isinstance(links,list): return False
    rels={}
    for link in links:
        attrs=link.get('attributes',{}) if isinstance(link,dict) else {}
        if isinstance(attrs,dict) and attrs.get('rel') in ('self','first','last','next'):
            rel=attrs['rel']
            if rel in rels: return False
            rels[rel]=link_page(attrs.get('href'),app_id,country)
    return (has_reviews(feed) and rels=={'self':page,'first':1,'last':page,'next':page+1})

def recover_page(fetch,page,app_id,country,can_retry=lambda:True,pause=lambda:None,limit=10):
    """Bounded verification. fetch takes a page number and returns its feed.
    A blank page-one response alone never establishes exhaustion.
    """
    feed=fetch(page)
    attempts=1
    if not has_reviews(feed) and can_retry():
        pause()
        feed=fetch(page)
        attempts+=1
    if not has_reviews(feed) and empty_signature(feed,page,app_id,country):
        return feed,EMPTY,False,{'attempts':attempts,'evidence':'empty response; availability unverified'}
    nxt,terminal=pagination(feed,page,app_id,country,has_reviews(feed),limit)
    evidence={'attempts':attempts,'evidence':'validated pagination metadata' if terminal else 'pagination observed'}
    if last_next_conflict(feed,page,app_id,country) and nxt==str(page+1) and can_retry():
        following=fetch(page+1)
        evidence['confirmation_requests']=1
        if empty_signature(following,page+1,app_id,country) and can_retry():
            pause()
            following=fetch(page+1)
            evidence['confirmation_requests']=2
            if empty_signature(following,page+1,app_id,country):
                nxt,terminal=None,True
                evidence['evidence']='nonempty advertised last page followed by two matching empty pages'
        if not terminal:
            evidence['evidence']='advertised last page conflict not confirmed'
    return feed,nxt,terminal,evidence
