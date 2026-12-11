"""Bounded public Apple review sources. No credentials or reviewer identity fields."""
from urllib.parse import urlsplit,parse_qs,urlencode
import re

def rss_urls(country,app_id,page):
    base=f'https://itunes.apple.com/{country}/rss'
    return [f'{base}/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json',
            f'{base}/customerreviews/id={app_id}/page={page}/sortby=mostrecent/json',
            f'{base}/customerReviews/id={app_id}/sortBy=mostRecent/page={page}/json']

def web_url(country,app_id,offset=0):
    return f'https://apps.apple.com/api/apps/v1/catalog/{country}/apps/{app_id}/reviews?'+urlencode(dict(platform='web',limit=20,sort='recent',offset=offset))

def parse_web_page(payload,country,app_id,offset):
    if not isinstance(payload,dict) or payload.get('errors') or not isinstance(payload.get('data'),list):
        raise ValueError('Invalid Apple website review envelope')
    rows=[]; rejected=0
    for item in payload['data']:
        try:
            rid=item['id']; attrs=item['attributes']; stars=attrs['rating']; body=attrs['review']
            if not isinstance(rid,str) or not rid or type(stars) is not int or not 1<=stars<=5 or not isinstance(body,str): raise ValueError()
            rows.append((rid,stars,body))
        except (KeyError,TypeError,ValueError): rejected+=1
    nxt=payload.get('next')
    # A wholly empty response is not evidence of exhaustion.
    if not rows: return rows,'EMPTY_FEED_UNVERIFIED',False,rejected
    if nxt is None:
        # Website contract uses next when further pages exist. Require a short,
        # nonempty, clean page; a full page without next is ambiguous.
        terminal=len(payload['data'])<20 and not rejected
        return rows,None if terminal else 'PAGINATION_UNVERIFIED',terminal,rejected
    if not isinstance(nxt,str): return rows,'PAGINATION_UNVERIFIED',False,rejected
    try:
        u=urlsplit(nxt)
        expected=f'/api/apps/v1/catalog/{country}/apps/{app_id}/reviews'
        q=parse_qs(u.query)
        if u.netloc and (u.scheme!='https' or u.hostname!='apps.apple.com' or u.username or u.password): raise ValueError()
        if u.path!=expected: raise ValueError()
        if q.get('sort',['recent'])!=['recent'] or q.get('platform',['web'])!=['web']: raise ValueError()
        values=q.get('offset',[])
        if len(values)!=1 or not re.fullmatch(r'\d+',values[0]): raise ValueError()
        n=int(values[0])
        if not offset<n<=500: raise ValueError()
    except (TypeError,ValueError): return rows,'PAGINATION_UNVERIFIED',False,rejected
    return rows,'web:'+str(n),False,rejected
