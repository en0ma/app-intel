import unittest
from ios_pagination import pagination, restore_cursor, recover_page, LIMIT, UNVERIFIED, EMPTY

def link(rel,page,app='123',country='us'):
    return {'attributes':{'rel':rel,'href':f'https://itunes.apple.com/{country}/rss/customerreviews/page={page}/id={app}/sortby=mostrecent/json'}}

def empty(page):
    return {'link':[link('self',page)]+[{'attributes':{'rel':rel,'href':''}} for rel in ('first','last','previous','next')]}

def populated(page,last,count=7):
    return {'entry':[{'im:rating':{'label':'5'},'id':{'label':str(i)}} for i in range(count)],
            'link':[link('self',page),link('first',1),link('last',last),link('next',page+1)]}

class ApplePagination(unittest.TestCase):
    def test_actual_apple_last_next_contradiction(self):
        calls=[]
        def fetch(page):
            calls.append(page)
            return populated(1,1) if page==1 else empty(page)
        feed,nxt,terminal,evidence=recover_page(fetch,1,'123','us')
        self.assertEqual(calls,[1,2,2])
        self.assertEqual((nxt,terminal),(None,True))
        self.assertEqual(evidence['confirmation_requests'],2)
        self.assertEqual(len(feed['entry']),7)
    def test_intermediate_empty_then_valid(self):
        calls=[]
        def fetch(page):
            calls.append(page)
            return empty(1) if len(calls)==1 else populated(1,3)
        feed,nxt,terminal,evidence=recover_page(fetch,1,'123','us')
        self.assertEqual(calls,[1,1])
        self.assertEqual((nxt,terminal),('2',False))
        self.assertEqual(evidence['attempts'],2)
    def test_empty_first_page_not_exhausted(self):
        calls=[]
        def fetch(page):
            calls.append(page)
            return empty(page)
        _,nxt,terminal,_=recover_page(fetch,1,'123','us')
        self.assertEqual(calls,[1,1])
        self.assertEqual((nxt,terminal),(EMPTY,False))
    def test_conflicting_next_contains_reviews(self):
        _,nxt,terminal,_=recover_page(lambda page:populated(page,1 if page==1 else 3),1,'123','us')
        self.assertEqual((nxt,terminal),('2',False))
    def test_confirmation_intermittent_empty_not_terminal(self):
        calls=[]
        def fetch(page):
            calls.append(page)
            return populated(1,1) if page==1 else empty(2) if len(calls)==2 else populated(2,3)
        _,nxt,terminal,_=recover_page(fetch,1,'123','us')
        self.assertEqual(calls,[1,2,2])
        self.assertEqual((nxt,terminal),('2',False))
    def test_no_retry_when_budget_expired(self):
        calls=[]
        def fetch(page):
            calls.append(page)
            return populated(1,1)
        _,nxt,terminal,_=recover_page(fetch,1,'123','us',can_retry=lambda:False)
        self.assertEqual(calls,[1])
        self.assertEqual((nxt,terminal),('2',False))
    def test_advertised_next(self):
        self.assertEqual(pagination({'link':[link('self',1),link('last',3),link('next',2)]},1,'123','us',True),('2',False))
    def test_last_with_self_referential_next(self):
        self.assertEqual(pagination({'link':[link('self',3),link('last',3),link('next',3)]},3,'123','us',True),(None,True))
    def test_single_page_empty_feed(self):
        self.assertEqual(pagination({'link':[link('self',1),link('last',1)]},1,'123','us',False),(None,True))
    def test_limit_is_not_terminal(self):
        self.assertEqual(pagination({'link':[link('self',10),link('last',11),link('next',11)]},10,'123','us',True),(LIMIT,False))
        # Simulate ten recovery slices loading the same persisted limit.
        for _ in range(10):
            self.assertEqual(restore_cursor([('10',LIMIT,0)]),LIMIT)
    def test_legacy_null_does_not_restart(self):
        self.assertEqual(restore_cursor([('10',None,0)]),UNVERIFIED)
        self.assertEqual(restore_cursor([('3',None,1)]),None)
    def test_bad_links(self):
        for links in ([link('next',2,app='456')],[link('next',2,country='gb')],[link('self',2),link('last',1)],[]):
            self.assertEqual(pagination({'link':links},1,'123','us',False),(UNVERIFIED,False))
    def test_resume_at_next_page(self):
        self.assertEqual(restore_cursor([('', '2',0),('2','3',0)]),'3')
if __name__=='__main__': unittest.main()
