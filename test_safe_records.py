import unittest
from safe_records import normalize_apps, normalize_reviews
class Records(unittest.TestCase):
    def test_apps(self):
        self.assertEqual(normalize_apps([None, {'appId':'valid','score':None,'ratings':{},'title':None}]),[{'appId':'valid','title':None,'score':None,'ratings':None,'installs':None}])
    def test_reviews(self):
        good={'reviewId':'r','score':3,'content':'text'}
        self.assertEqual(normalize_reviews([None,{'reviewId':'bad','score':None},good]),[good])
    def test_invalid_envelope(self):
        for fn in (normalize_apps,normalize_reviews):
            with self.assertRaises(ValueError): fn(None)
            with self.assertRaises(ValueError): fn([None])
    def test_nested_search(self):
        from safe_records import parse_search_dataset
        from types import SimpleNamespace
        class Spec:
            def extract_content(self,card): return card[0]
        specs=SimpleNamespace(SearchResult={'appId':Spec()},SearchResultOnTop={'appId':Spec()})
        section=[None]*24
        section[22]=[[None,['valid'],['valid'],['second']]]
        section[23]=[None]*17
        dataset={'ds:4':[[None,[None,[],section]]]}
        self.assertEqual([r['appId'] for r in parse_search_dataset(dataset,specs,20)],['valid','second'])
        with self.assertRaises(ValueError): parse_search_dataset({'ds:4':[None]},specs,20)
    def test_review_frames(self):
        import json
        from types import SimpleNamespace
        from safe_records import parse_review_page
        class Regex:
            def findall(self,dom): return [dom]
        regex=SimpleNamespace(REVIEWS=Regex())
        frame=lambda payload: json.dumps([[None,None,payload]])
        self.assertEqual(parse_review_page(frame(json.dumps([[['r']],['next']])),regex),([['r']],'next'))
        with self.assertRaises(ValueError): parse_review_page(frame(json.dumps([None,None])),regex)
        with self.assertRaises(ValueError): parse_review_page(frame(None),regex)
        with self.assertRaises(ValueError): parse_review_page(frame(json.dumps([{}])),regex)
if __name__=='__main__': unittest.main()
