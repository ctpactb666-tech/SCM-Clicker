"""Energy uses persisted time and unlocks the open Mini App after a server refresh."""
import json
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import clicker_api as api


class EnergyClockTests(unittest.TestCase):
    def test_reopening_preserves_partial_minute_and_never_grants_tap_income(self):
        with tempfile.TemporaryDirectory() as folder:
            engine=create_engine('sqlite:///'+folder+'/energy.db')
            api.Base.metadata.create_all(engine)
            sessions=sessionmaker(bind=engine)
            start=datetime(2026,11,3,10)
            class Clock(datetime):
                current=start
                @classmethod
                def utcnow(cls): return cls.current
            with sessions() as db:
                db.add(api.ClickerAccount(user_id=1,energy=0,max_energy=2,
                    last_energy_at=start,last_income_at=start,auto_per_sec=0,
                    e_balance=3,xp=0))
                db.commit()
            try:
                with (patch.object(api,'datetime',Clock),
                      patch.object(api,'setting',side_effect=lambda db,key,default: '60' if key=='energy_regen_seconds' else default)):
                    for seconds,energy,left in ((10,0,50),(30,0,30),(59,0,1),
                                               (60,1,60),(70,1,50),(119,1,1),(120,2,0)):
                        Clock.current=start+timedelta(seconds=seconds)
                        # A fresh session models an exit and reentry.
                        with sessions() as db:
                            row=db.query(api.ClickerAccount).one()
                            api.regen(db,row)
                            db.commit()
                            self.assertEqual(row.energy,energy)
                            self.assertEqual(api.passive_timing(row,60)['energy_seconds_to_next'],left)
                            self.assertEqual(row.e_balance,3)
                    Clock.current=start+timedelta(days=1)
                    with sessions() as db:
                        row=db.query(api.ClickerAccount).one()
                        api.regen(db,row)
                        row.energy-=1
                        db.commit()
                    Clock.current+=timedelta(seconds=59)
                    with sessions() as db:
                        row=db.query(api.ClickerAccount).one()
                        api.regen(db,row)
                        self.assertEqual(row.energy,1)
                        self.assertEqual(api.passive_timing(row,60)['energy_seconds_to_next'],1)
            finally:
                engine.dispose()

    def test_auto_progress_is_not_reset_by_a_state_response(self):
        now=datetime.utcnow()
        from types import SimpleNamespace
        a=SimpleNamespace(energy=1,max_energy=2,last_energy_at=now-timedelta(seconds=20),
                          last_income_at=now-timedelta(seconds=35))
        timing=api.passive_timing(a,60)
        self.assertEqual(timing['energy_seconds_to_next'],40)
        self.assertAlmostEqual(timing['auto_cycle_progress'],35,delta=1)


@unittest.skipUnless(shutil.which('node'),'Node.js required for live timer regression')
class EnergyBrowserTimerTests(unittest.TestCase):
    def test_timer_refreshes_unlocks_and_rejects_stale_read_after_a_tap(self):
        src=(Path(__file__).resolve().parents[1]/'index.html').read_text()
        apply=src[src.index('function apply(s){'):src.index('function setAvatarPhoto(')]
        energy=src[src.index('let energySecondsLeft='):src.index('// Автодобыча начисляется')]
        lock=src[src.index('let tapEnergyLocked='):src.index('function apply(s){')]
        harness=r'''
const assert=require('node:assert/strict');
let clock=0,mode='user',state=null,tapSending=false,tapQueue=0,tapRevision=0;
let autoPulseActive=false,autoHasRate=false,energyLocked=false;
const document={hidden:false},performance={now:()=>clock},timers=[];
const coin={classList:{toggle:(name,v)=>{energyLocked=v}},setAttribute:()=>{}};
const timer={textContent:''};
const $=id=>id==='coin'?coin:id==='energyTimer'?timer:null;
const fmt=n=>String(n),setAvatarPhoto=()=>{},syncAutoCycle=()=>{};
const validGameState=s=>!!s&&s.energy!=null,reportClientError=()=>{};
const setInterval=f=>timers.push(f);
let calls=0,reply={user_id:1,energy:1,max_energy:2,energy_seconds_to_next:60};
let api=async()=>{calls++;return reply};
'''
        assertions=r'''
(async()=>{
apply({user_id:1,energy:0,max_energy:2,energy_seconds_to_next:60});
assert.equal(energyLocked,true);
clock=59000;timers[0]();assert.equal(calls,0);assert.match(timer.textContent,/00:01/);
clock=60000;timers[0]();timers[0]();await new Promise(setImmediate);
assert.equal(calls,1);assert.equal(state.energy,1);assert.equal(energyLocked,false);
// Hidden time still elapses; a short return does not restart sixty seconds.
clock=100000;apply({user_id:1,energy:0,max_energy:2,energy_seconds_to_next:60});
document.hidden=true;clock=130000;timers[0]();document.hidden=false;timers[0]();
assert.match(timer.textContent,/00:30/);assert.equal(calls,1);
let resolve;api=()=>{calls++;return new Promise(r=>{resolve=r})};
clock=160000;timers[0]();tapRevision++;state.energy=0;
resolve({user_id:1,energy:9,max_energy:10,energy_seconds_to_next:60});
await new Promise(setImmediate);assert.equal(state.energy,0);
})().catch(e=>{console.error(e);process.exit(1)});
'''
        result=subprocess.run(['node','-'],input=harness+lock+apply+energy+assertions,
                              text=True,capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
