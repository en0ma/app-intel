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
if __name__=='__main__': unittest.main()
