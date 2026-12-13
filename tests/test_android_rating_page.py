import sys, types, unittest, importlib.util
from unittest.mock import patch
from contextlib import contextmanager
from types import SimpleNamespace

chat=types.ModuleType('party_android_chat')
class ChatError(Exception): pass
chat.ChatError=ChatError
chat.current_actor=lambda c,t:(7,'user','name')
def number(value,low,high):
    if type(value) is not int or not low<=value<=high: raise ChatError('invalid_number')
    return value
chat.number=number

def entry(uid,name,score):
    return SimpleNamespace(user_id=uid,name=name,times_donat=score,times_ruby=0,times_guest=0,tickets_total=score*10,ruby_total=0)

class Field:
    def in_(self,values): return values
class Participant:
    user_id=Field();game_nickname=Field();game_tag=Field()
models=types.ModuleType('models');models.Participant=Participant
class Query:
    def __init__(self, rows): self.rows=rows
    def filter(self,ids): self.ids=set(ids);return self
    def all(self): return [r for r in self.rows if r[0] in self.ids]
class Session:
    def __init__(self, rows): self.rows=rows
    def query(self,*args): return Query(self.rows)
class Database:
    entries=[entry(i,'Player '+str(i),101-i) for i in range(1,101)]
    def __init__(self): self.db=Session([(i,'Nick '+str(i),'TAG'+str(i)) for i in range(1,101)])
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def get_badge_leaderboard(self,limit): return self.entries[:limit]
    def get_badge_leaderboard_by_role(self,role,limit): return self.entries[:limit]
    def get_user_badge_rank(self,uid): return uid
    def get_user_badge_rank_by_role(self,role,uid): return uid
    def get_user_badge_stats(self,uid): return self.entries[uid-1]
    def get_setting(self,*args): return ''
db=types.ModuleType('database');db.Database=Database
class Engine:
    @contextmanager
    def connect(self): yield object()

class RatingPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules=patch.dict(sys.modules, {'party_android_chat':chat,'models':models,'database':db})
        cls.modules.start()
        here=__import__('pathlib').Path(__file__).resolve()
        source=here.with_name('party_android_reports.py')
        if not source.exists(): source=here.parent.parent/'party_android_reports.py'
        spec=importlib.util.spec_from_file_location('rating_reports_under_test', source)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);cls.avatar_patch=patch.object(module,'_rating_avatar_versions',return_value={});cls.avatar_patch.start()
        cls.Reports=module.Reports
    @classmethod
    def tearDownClass(cls): cls.avatar_patch.stop();cls.modules.stop()
    def setUp(self): self.reports=self.Reports(Engine())
    def test_existing_api_remains_compatible(self):
        data=self.reports.call('x','rating',{'category':'all','limit':20})
        self.assertEqual(len(data['rows']),20)
        self.assertNotIn('has_more',data)
        self.assertEqual(data['mine']['rank'],7)
    def test_page_keeps_global_places_and_last_page(self):
        page=self.reports.call('x','rating_page',{'category':'all','limit':40,'offset':80})
        self.assertEqual([x['rank'] for x in page['rows']],list(range(81,101)))
        self.assertEqual(page['total'],100)
        self.assertFalse(page['has_more'])
    def test_search_nickname_and_tag_beyond_top_50(self):
        for query in ('tag75','nick 75'):
            page=self.reports.call('x','rating_page',{'category':'ruby','limit':10,'query':query})
            self.assertEqual([(x['rank'],x['tag']) for x in page['rows']],[(75,'TAG75')])
    def test_invalid_queries_rejected(self):
        with self.assertRaises(ChatError): self.reports.call('x','rating_page',{'query':'x'*51})
        with self.assertRaises(ChatError): self.reports.call('x','rating_page',{'offset':-1})
if __name__=='__main__': unittest.main()
