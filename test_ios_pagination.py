import unittest
from ios_pagination import pagination, restore_cursor, LIMIT, UNVERIFIED

def link(rel,page,app='123',country='us'):
    return {'attributes':{'rel':rel,'href':f'https://itunes.apple.com/{country}/rss/customerreviews/page={page}/id={app}/sortby=mostrecent/json'}}

class ApplePagination(unittest.TestCase):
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
