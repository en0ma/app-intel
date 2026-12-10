import logging
import math

def number(value, integer=False):
    if isinstance(value,bool) or not isinstance(value,(int,float)): return None
    if not math.isfinite(value): return None
    return int(value) if integer else float(value)

def normalize_apps(rows):
    if not isinstance(rows,list): raise ValueError('Invalid app list')
    out=[]
    for x in rows:
        if not isinstance(x,dict) or not isinstance(x.get('appId'),str) or not x['appId'].strip():
            logging.warning('Skipping malformed app card'); continue
        out.append(dict(appId=x['appId'],title=x.get('title') if isinstance(x.get('title'),str) else None,score=number(x.get('score')),ratings=number(x.get('ratings'),True),installs=x.get('installs') if isinstance(x.get('installs'),str) else None))
    if rows and not out: raise ValueError('All app cards malformed')
    return out

def normalize_reviews(rows):
    if not isinstance(rows,list): raise ValueError('Invalid review list')
    out=[]
    for x in rows:
        if not isinstance(x,dict) or not isinstance(x.get('reviewId'),str) or not x['reviewId'].strip() or not isinstance(x.get('content'),str) or type(x.get('score')) is not int or not 1<=x['score']<=5:
            logging.warning('Skipping malformed review record'); continue
        out.append(x)
    if rows and not out: raise ValueError('All review records malformed')
    return out

def at(value,*path):
    for index in path:
        if not isinstance(value,list) or index>=len(value): return None
        value=value[index]
    return value

def parse_search_dataset(dataset,specs,n_hits):
    from urllib.parse import parse_qs,urlsplit
    sections=at(dataset.get('ds:4'),0,1)
    if not isinstance(sections,list): raise ValueError('Missing or malformed search sections')
    featured=[]; regular=[]
    for section in sections:
        if not isinstance(section,list): continue
        card=at(section,23,16)
        if isinstance(card,list): featured.append(card)
        cards=at(section,22,0)
        if isinstance(cards,list): regular.extend(x for x in cards if isinstance(x,list))
    out=[]; seen=set()
    for cards,fields in ((featured,specs.SearchResultOnTop),(regular,specs.SearchResult)):
        for card in cards:
            row={}
            for key,spec in fields.items():
                try: row[key]=spec.extract_content(card)
                except (TypeError,IndexError,KeyError,AttributeError,ValueError): row[key]=None
            if not row.get('appId') and cards is featured:
                spec=getattr(specs,'SearchDetailLink',None)
                if spec:
                    try:
                        link=spec.extract_content(card)
                        if isinstance(link,str): row['appId']=parse_qs(urlsplit(link).query).get('id',[None])[0]
                    except (TypeError,ValueError,IndexError,AttributeError): pass
            app_id=row.get('appId')
            if isinstance(app_id,str) and app_id and app_id not in seen:
                out.append(row); seen.add(app_id)
                if len(out)>=n_hits: return out
    if not out: raise ValueError('Search response contains no usable app cards')
    return out

def install_safe_parser():
    import google_play_scraper as gp
    try:
        from google_play_scraper.constants.element import ElementSpecs
        from google_play_scraper.constants.regex import Regex
        from google_play_scraper.constants.request import Formats
    except ImportError:
        # Fixture module used by the offline checkpoint test.
        return
    import json
    from urllib.parse import quote
    from urllib.request import urlopen
    def search(query,n_hits=30,lang='en',country='us',**kwargs):
        if n_hits<=0: return []
        url=Formats.Searchresults.build(query=quote(query),lang=lang,country=country)
        # Preserve actual HTTP status and Retry-After; no hidden fallback requests.
        with urlopen(url,timeout=kwargs.get('timeout') or 30) as response:
            dom=response.read().decode('utf-8')
        dataset={}
        for match in Regex.SCRIPT.findall(dom):
            keys=Regex.KEY.findall(match); values=Regex.VALUE.findall(match)
            if keys and values:
                try: dataset[keys[0]]=json.loads(values[0])
                except (ValueError,TypeError): logging.warning('Malformed search script block')
        return parse_search_dataset(dataset,ElementSpecs,n_hits)
    gp.search=search
    logging.info('Installed null-safe Google Play search parser')

    def reviews(app_id,lang='en',country='us',sort=None,count=100,**kwargs):
        from urllib.request import Request
        if sort is None: sort=gp.Sort.NEWEST
        url=Formats.Reviews.build(lang=lang,country=country)
        result=[]; seen=set(); token=None; cursors=set()
        while len(result)<count:
            body=Formats.Reviews.build_body(app_id,sort.value,count-len(result),'null','null',token)
            if isinstance(body,str): body=body.encode()
            req=Request(url,data=body,headers={'content-type':'application/x-www-form-urlencoded'})
            with urlopen(req,timeout=kwargs.get('timeout') or 30) as response:
                dom=response.read().decode('utf-8')
            items,next_token=parse_review_page(dom,Regex,token)
            for card in items:
                if not isinstance(card,list): continue
                row={}
                for key,spec in ElementSpecs.Review.items():
                    try: row[key]=spec.extract_content(card)
                    except (TypeError,IndexError,KeyError,AttributeError,ValueError): row[key]=None
                rid=row.get('reviewId')
                if isinstance(rid,str) and rid not in seen:
                    result.append(row); seen.add(rid)
            if not next_token: break
            if next_token in cursors: raise ValueError('Repeated review cursor')
            cursors.add(next_token)
            if len(cursors)>=20: raise ValueError('Review pagination safety limit')
            token=next_token
            if len(seen)==0: raise ValueError('Review page has no valid IDs')
        return result[:count],None
    gp.reviews=reviews

def parse_review_page(dom,regex,token=None):
    import json
    matches=regex.REVIEWS.findall(dom)
    if not matches: raise ValueError('Missing review response frame')
    frame=at(json.loads(matches[0]),0)
    payload=at(frame,2)
    if payload is None:
        if token and at(frame,5)==[3]: return [],None
        raise ValueError('Missing review payload')
    if not isinstance(payload,str): raise ValueError('Invalid review payload type')
    page=json.loads(payload)
    if not isinstance(page,list) or not page: raise ValueError('Invalid review page')
    items=page[0]
    if items is None: items=[]
    if not isinstance(items,list): raise ValueError('Invalid review items')
    cursor=at(page,1)
    next_token=cursor[-1] if isinstance(cursor,list) and cursor else None
    return items,next_token if isinstance(next_token,str) and next_token else None
