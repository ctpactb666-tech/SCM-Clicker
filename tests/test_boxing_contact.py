"""Exercise production boxing functions without a database or external packages."""
import ast, json, unittest
from pathlib import Path
from types import SimpleNamespace

tree=ast.parse((Path(__file__).resolve().parents[1]/'city.py').read_text())
names={'BOXING_COSTS','boxing_event','boxing_resolve','boxing_move','advance_boxing_bot'}
nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.Assign)) and (getattr(n,'name',None) in names or isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in names for t in n.targets))]
scope={'encode':json.dumps}
exec(compile(ast.Module(body=nodes,type_ignores=[]),'city.py','exec'),scope)
move=scope['boxing_move'];resolve=scope['boxing_resolve']

class BoxingContact(unittest.TestCase):
 def setUp(self):
  self.bout=SimpleNamespace(p1=1,p2=2,status='active')
  self.body={'health':[100,100],'stamina':[100,100],'stamina_at':100,'last':[0,0],'guard':[0,0],'dodge':[0,0],'starts':100,'expires':220}
 def test_damage_only_at_contact(self):
  move(self.bout,self.body,0,'boxing_jab',101)
  self.assertEqual(self.body['health'],[100,100])
  resolve(self.bout,self.body,101.17)
  self.assertEqual(self.body['health'],[100,92])
  resolve(self.bout,self.body,101.5)
  self.assertEqual(self.body['health'],[100,92])
 def test_far_punch_misses(self):
  self.body['positions']=[200,800]
  move(self.bout,self.body,0,'boxing_jab',101)
  resolve(self.bout,self.body,102)
  self.assertEqual(self.body['health'],[100,100]);self.assertEqual(self.body['event']['result'],'miss')
 def test_step_into_range_then_hit(self):
  move(self.bout,self.body,0,'boxing_step',101,1)
  move(self.bout,self.body,0,'boxing_heavy',101.2)
  resolve(self.bout,self.body,101.6)
  self.assertEqual(self.body['health'][1],83)
 def test_defence_during_windup(self):
  move(self.bout,self.body,0,'boxing_jab',101)
  move(self.bout,self.body,1,'boxing_dodge',101.1)
  resolve(self.bout,self.body,101.2)
  self.assertEqual(self.body['health'][1],100);self.assertEqual(self.body['event']['result'],'dodge')
 def test_guard_and_release(self):
  move(self.bout,self.body,1,'boxing_guard',101)
  move(self.bout,self.body,0,'boxing_jab',101.1)
  resolve(self.bout,self.body,101.3)
  self.assertEqual(self.body['health'][1],98)
  move(self.bout,self.body,1,'boxing_guard_release',101.4)
  self.assertEqual(self.body['guard'][1],0)
 def test_retreat_during_windup(self):
  move(self.bout,self.body,0,'boxing_jab',101)
  move(self.bout,self.body,1,'boxing_step',101.1,1)
  resolve(self.bout,self.body,101.2)
  self.assertEqual(self.body['event']['result'],'miss')
 def test_no_crossing_or_spam(self):
  for i in range(15):move(self.bout,self.body,0,'boxing_step',101+i*.2,1)
  self.assertGreaterEqual(self.body['positions'][1]-self.body['positions'][0],150)
  with self.assertRaises(ValueError):move(self.bout,self.body,0,'boxing_step',103.81,1)
 def test_cooldown_and_windup_cannot_be_cancelled(self):
  move(self.bout,self.body,0,'boxing_jab',101)
  with self.assertRaises(ValueError):move(self.bout,self.body,0,'boxing_guard',101.1)
  with self.assertRaises(ValueError):move(self.bout,self.body,0,'boxing_jab',101.3)
 def test_knockout_blocks_other_pending_hit(self):
  self.body['health']=[100,8]
  move(self.bout,self.body,0,'boxing_jab',101)
  move(self.bout,self.body,1,'boxing_jab',101.05)
  resolve(self.bout,self.body,102)
  self.assertEqual(self.bout.status,'finished');self.assertEqual(self.body['winner'],1)
  self.assertEqual(self.body['health'],[100,0])
 def test_bot_same_result_for_sparse_and_dense_ticks(self):
  import copy
  self.bout.p2=0;self.body.update(bot={'gender':'male'},bot_next=100.65,bot_seq=0)
  b=copy.deepcopy(self.body);bout=copy.copy(self.bout)
  for n in range(1,121):scope['advance_boxing_bot'](self.bout,self.body,100+n*.1)
  scope['advance_boxing_bot'](bout,b,112)
  self.assertEqual(self.body['health'],b['health']);self.assertEqual(self.body['positions'],b['positions'])
 def test_pending_hit_survives_save_reload(self):
  move(self.bout,self.body,0,'boxing_jab',101)
  body=json.loads(json.dumps(self.body));resolve(self.bout,body,102)
  self.assertEqual(body['health'][1],92)

if __name__=='__main__':unittest.main(verbosity=2)
