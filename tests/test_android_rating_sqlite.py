import importlib.util, sys, types, unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import BigInteger, Column, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

Base=declarative_base()
class Participant(Base):
    __tablename__='participants'
    user_id=Column(BigInteger,primary_key=True)
    game_nickname=Column(String(100))
    game_tag=Column(String(50))
class Rating(Base):
    __tablename__='ratings'
    user_id=Column(BigInteger,primary_key=True);name=Column(String(255))
    times_donat=Column(Integer);times_ruby=Column(Integer);times_guest=Column(Integer)
    tickets_total=Column(Integer);ruby_total=Column(Integer)

class ChatError(Exception): pass
chat=types.ModuleType('party_android_chat');chat.ChatError=ChatError;chat.current_actor=lambda c,t:(7,'user','test')
def number(v,lo,hi):
    if type(v) is not int or not lo<=v<=hi: raise ChatError('invalid')
    return v
chat.number=number
models=types.ModuleType('models');models.Participant=Participant
engine=create_engine('sqlite://')
Session=sessionmaker(bind=engine,expire_on_commit=False)
class Database:
    def __init__(self):self.db=Session()
    def __enter__(self):return self
    def __exit__(self,*args):self.db.close()
    def get_badge_leaderboard(self,limit):
        rows=self.db.query(Rating).all();rows.sort(key=lambda r:r.times_donat+r.times_ruby+r.times_guest,reverse=True);return rows[:limit]
    def get_badge_leaderboard_by_role(self,role,limit):
        fields={'donat':'tickets_total','ruby':'ruby_total','guest':'times_guest'}
        counts={'donat':'times_donat','ruby':'times_ruby','guest':'times_guest'}
        rows=[r for r in self.db.query(Rating).all() if getattr(r,counts[role])>0];rows.sort(key=lambda r:getattr(r,fields[role]),reverse=True);return rows[:limit]
    def get_user_badge_rank(self,uid):return next((i for i,r in enumerate(self.get_badge_leaderboard(1000000),1) if r.user_id==uid),None)
    def get_user_badge_rank_by_role(self,role,uid):return next((i for i,r in enumerate(self.get_badge_leaderboard_by_role(role,1000000),1) if r.user_id==uid),None)
    def get_user_badge_stats(self,uid):return self.db.get(Rating,uid)
    def get_setting(self,*args):return ''
db=types.ModuleType('database');db.Database=Database
class RatingSqliteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(engine)
        with Session.begin() as s:
            for i in range(1,1006):
                s.add(Rating(user_id=i,name=f'Player {i}',times_donat=1006-i,times_ruby=0,times_guest=0,tickets_total=1006-i,ruby_total=0))
                if i!=73:s.add(Participant(user_id=i,game_nickname=f'Nick {i}',game_tag=f'TAG{i}'))
        cls.modules=patch.dict(sys.modules,{'party_android_chat':chat,'models':models,'database':db});cls.modules.start()
        source=Path(__file__).resolve().with_name('party_android_reports.py')
        if not source.exists():source=Path(__file__).resolve().parent.parent/'party_android_reports.py'
        spec=importlib.util.spec_from_file_location('rating_sqlite_under_test',source);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);cls.avatar_patch=patch.object(module,'_rating_avatar_versions',return_value={});cls.avatar_patch.start()
        cls.reports=module.Reports(engine)
    @classmethod
    def tearDownClass(cls):cls.avatar_patch.stop();cls.modules.stop();Base.metadata.drop_all(engine)
    def test_batched_search_and_absolute_rank(self):
        result=self.reports.call('x','rating_page',{'category':'all','query':'TAG1005','limit':30})
        self.assertEqual([(r['rank'],r['tag']) for r in result['rows']],[(1005,'TAG1005')]);self.assertEqual(result['mine']['rank'],7)
    def test_page_missing_participant_and_legacy(self):
        result=self.reports.call('x','rating_page',{'category':'all','offset':70,'limit':5})
        self.assertEqual([r['rank'] for r in result['rows']],[71,72,73,74,75]);self.assertEqual(result['rows'][2]['tag'],'');self.assertTrue(result['has_more'])
        old=self.reports.call('x','rating',{'category':'all','limit':20});self.assertEqual(len(old['rows']),20);self.assertNotIn('has_more',old)
if __name__=='__main__':unittest.main()
