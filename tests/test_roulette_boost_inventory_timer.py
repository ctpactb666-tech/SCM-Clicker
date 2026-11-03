"""A stored boost can be activated once, counts down, then leaves active gifts."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which('node'),'Node.js required for inventory UI regression')
class BoostInventoryTimerTests(unittest.TestCase):
    def test_use_button_countdown_and_expiry_share_server_clock(self):
        src=(Path(__file__).resolve().parents[1]/'roulette.js').read_text()
        code=src[src.index('let inventoryServerMs='):src.index('async function loadInventory(')]
        harness=r'''
const assert=require('node:assert/strict');
let clock=0;const performance={now:()=>clock};
let inventoryTab='active',inventoryData={prizes:[]};
const nodes={activePrizeCount:{},usedPrizeCount:{},myPrizeList:{}};
const $=id=>nodes[id],fmt=n=>String(n),esc=s=>String(s),at=s=>String(s),dateStr=s=>s;
const icons={boost:'boost'},document={querySelectorAll:()=>[]};
'''
        checks=r'''
const start=Date.parse('2026-11-03T10:00:00Z');
inventoryServerMs=start;inventoryReceivedAt=0;
const prize={id:1,kind:'boost',title:'x2 1 hour',amount:60,status:'active',acquired_at:'2026-11-01T10:00:00Z'};
inventoryData.prizes=[prize];renderInventory();
assert.match(nodes.myPrizeList.innerHTML,/data-useprize="1"/);
prize.status='activated';prize.expires_at='2026-11-03T11:00:00Z';
clock=300000;renderInventory();
assert.match(nodes.myPrizeList.innerHTML,/Используется · осталось 55:00/);
assert.doesNotMatch(nodes.myPrizeList.innerHTML,/data-useprize/);
clock=3599000;renderInventory();assert.match(nodes.myPrizeList.innerHTML,/00:01/);
clock=3600000;renderInventory();
assert.equal(nodes.activePrizeCount.textContent,'0');
assert.equal(nodes.usedPrizeCount.textContent,'1');
inventoryTab='used';renderInventory();assert.match(nodes.myPrizeList.innerHTML,/Использован/);
assert.doesNotMatch(nodes.myPrizeList.innerHTML,/data-useprize/);
'''
        result=subprocess.run(['node','-'],input=harness+code+checks,
                              text=True,capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
