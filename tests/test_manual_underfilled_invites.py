"""Manual SCM Party game invitations ignore occupancy, not safety.

Tests both independent collections, saved collector, pending receipts, and
the once-per-round claim. No Telegram messages leave this test.
"""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from collector_ready import manual_invite_snapshot
from models import ParticipantRole
import handlers


class DB:
    def __init__(self):
        self.open={1: True,2: True}
        self.values={
            "collection_1_game_invite_published_token":"",
            "collection_test_mode":"0","collection_ready_invite_claim_1":"",
            "collection_ready_invite_claim_2":"",
        }
        self.people=[
            SimpleNamespace(role=ParticipantRole.DONAT,paid=True,approved_at=None,tickets=0),
            SimpleNamespace(role=ParticipantRole.DONAT,paid=False,approved_at=None,tickets=0),
            SimpleNamespace(role=ParticipantRole.RUBY,paid=True,approved_at=None,tickets=0),
        ]
        self.record=SimpleNamespace(status="open",settings_json='{}')
        self.two=[SimpleNamespace(user_id=303),SimpleNamespace(user_id=404)]

    def is_collection_roster_open(self,slot):return self.open[slot]
    def get_setting(self,k,default=""):return self.values.get(k,default)
    def get_current_collection_roster(self,slot):return self.people if slot==1 else []
    def get_collection_slot(self,slot):return self.record
    def get_collection_two_capacity(self):
        return {'donat':{'limit':3,'confirmed':2,'unconfirmed':0},
                'ruby':{'limit':1,'confirmed':0,'unconfirmed':0},
                'tickets':{'limit':10,'confirmed':0,'pending_registrations':0,'pending_topups':0},
                'guest':{'limit':0,'confirmed':0}}
    def get_collection_two_invite_recipients(self,exclude_id=None):return self.two

class Tests(unittest.TestCase):
    def setUp(self):self.db=DB()
    def ctx(self):
        return (patch('collector_ready.configured_collector',
                      return_value={"nick":"SCM Lead","tag":"ABC"}),
                patch('collector_ready.collector_round_token',side_effect=lambda _db,s:'t-11' if s==1 else 't-22'))
    def test_underfilled_first_round_still_has_manual_snapshot(self):
        a,b=self.ctx()
        with a,b:
            x=manual_invite_snapshot(self.db,1)
            self.assertEqual(x['participants'],2)
            self.assertFalse(x['filled'])
            self.assertEqual(x['token'],'t-11')
    def test_underfilled_second_round_independent(self):
        a,b=self.ctx()
        with a,b:
            self.assertEqual(manual_invite_snapshot(self.db,2)['participants'],2)
            self.db.open[1]=False
            self.assertIsNone(manual_invite_snapshot(self.db,1))
            self.assertEqual(manual_invite_snapshot(self.db,2)['slot'],2)
    def test_no_collector_no_players_closed_or_sent_round_denied(self):
        a,b=self.ctx()
        with a,b:
            self.db.people=[]
            self.assertIsNone(manual_invite_snapshot(self.db,1))
            self.db.people=[SimpleNamespace(role=ParticipantRole.RUBY,paid=True,approved_at=None,tickets=0)]
            self.db.values['collection_1_game_invite_published_token']='t-11'
            self.assertIsNone(manual_invite_snapshot(self.db,1))
            self.db.values['collection_1_game_invite_published_token']=''
            self.db.values['collection_ready_invite_claim_1']='t-11'
            self.assertIsNone(manual_invite_snapshot(self.db,1))
            self.db.values['collection_ready_invite_claim_1']=''
            self.db.open[1]=False
            self.assertIsNone(manual_invite_snapshot(self.db,1))
        with patch('collector_ready.configured_collector',return_value=None),b:
            self.db.open[1]=True
            self.assertIsNone(manual_invite_snapshot(self.db,1))
    def test_test_mode_uses_confirmed_even_if_unpaid(self):
        a,b=self.ctx()
        self.db.values['collection_test_mode']='1'
        self.db.people=[SimpleNamespace(role=ParticipantRole.DONAT,paid=False,approved_at=1,tickets=0),
                        SimpleNamespace(role=ParticipantRole.RUBY,paid=False,approved_at=None,tickets=0)]
        with a,b:self.assertEqual(manual_invite_snapshot(self.db,1)['participants'],1)
    def test_stale_manual_callback_cannot_send(self):
        async def run():
            callback=SimpleNamespace(
                from_user=SimpleNamespace(id=101), data='manual_invite:1:old',
                message=SimpleNamespace(chat=SimpleNamespace(type='private')),
                answer=AsyncMock())
            with (patch.object(handlers,'is_admin',return_value=True),
                  patch.object(handlers,'_run_bot_db',new_callable=AsyncMock,
                               return_value={'slot':1,'token':'new'}),
                  patch.object(handlers,'invsel_send',new_callable=AsyncMock) as publish):
                await handlers.ready_invite_one_tap(callback,MagicMock())
                publish.assert_not_awaited()
                self.assertTrue(callback.answer.await_args.kwargs['show_alert'])
        asyncio.run(run())
    def test_valid_manual_callback_uses_only_once_claim_and_existing_dispatch(self):
        async def run():
            callback=SimpleNamespace(
                from_user=SimpleNamespace(id=101),data='manual_invite:2:t-22',
                message=SimpleNamespace(chat=SimpleNamespace(type='private')),
                answer=AsyncMock(),bot=SimpleNamespace())
            state=SimpleNamespace(clear=AsyncMock(),
                get_data=AsyncMock(return_value={'invite_round_token':'t-22'}))
            call_details=[]
            async def db_call(fn,slot,*args):
                call_details.append((fn.__name__,slot,args))
                if fn is handlers._ready_invite_message_refs:return []
                if fn is handlers._claim_ready_invite:return True
                return {'slot':2,'token':'t-22'}
            with (patch.object(handlers,'is_admin',return_value=True),
                  patch.object(handlers,'_run_bot_db',side_effect=db_call),
                  patch.object(handlers,'prepare_saved_collector',new_callable=AsyncMock,return_value=True),
                  patch.object(handlers,'clear_ready_invite_messages',new_callable=AsyncMock),
                  patch.object(handlers,'invsel_send',new_callable=AsyncMock) as publish):
                await handlers.ready_invite_one_tap(callback,state)
                publish.assert_awaited_once_with(callback,state,from_ready=True)
                self.assertIn(('_claim_ready_invite',2,( 't-22',True)),call_details)
        asyncio.run(run())

if __name__ == '__main__':
    unittest.main()
