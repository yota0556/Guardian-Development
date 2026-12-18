"""Execute actual paid-license provisioning function with a mocked database boundary."""
import ast,sys,types,pathlib,datetime,unittest
from unittest.mock import patch,Mock
ROOT=pathlib.Path(__file__).resolve().parent
source=ast.parse((ROOT/'billing_webhooks.py').read_text());fn=next(x for x in source.body if isinstance(x,ast.FunctionDef) and x.name=='update_license_access');now=datetime.datetime(2026,12,18)
def ns(**kw):return types.SimpleNamespace(**kw)
class OwnerTests(unittest.TestCase):
 def provision(self,product='entrak',company='c',owners=None,allow=True,status='active',existing=None):
  owners=[ns(id='owner',enabled=True)] if owners is None else owners
  rows=[];audit=[];query=Mock();query.filter_by.return_value.all.return_value=owners
  def license_factory(**kw):return ns(id=99,**kw)
  def assignment(**kw):return ns(type='assignment',**kw)
  env={'get_linked_license':lambda c:existing,'snapshot':lambda l:vars(l).copy(),'now':lambda:now,'License':license_factory,'Assignment':assignment,'Customer':ns(query=query),'db':ns(session=ns(add=rows.append,flush=lambda:None)),'record':lambda *a,**kw:audit.append(kw),'g':ns(),'current_app':ns(logger=Mock())}
  exec(compile(ast.Module(body=[fn],type_ignores=[]),'billing_webhooks.py','exec'),env)
  stub=types.ModuleType('accounts');stub.account_available=lambda u:u.enabled
  ctx=dict(subscription=ns(status=status,stripe_subscription_id='sub_test',grace_until=None),item=ns(quantity=3 if company else 1,paid_through=now+datetime.timedelta(days=30),license_id=None),checkout=ns(license_id=None),account=ns(company_id=company,customer_id=None if company else 'user'),price=ns(product=product))
  with patch.dict(sys.modules,{'accounts':stub}): result=env['update_license_access'](ctx,allow_create=allow)
  return result,[x for x in rows if getattr(x,'type',None)=='assignment'],audit
 def test_enTrak_new_paid_assigns_one_owner(self):
  result,seats,audit=self.provision();self.assertEqual(result.seat_count,3);self.assertEqual([(s.license_id,s.customer_id) for s in seats],[(99,'owner')]);self.assertTrue(any('owner seat' in r['action'] for r in audit))
 def test_other_products_unchanged(self):
  self.assertEqual(self.provision(product='other')[1],[]);self.assertEqual(self.provision(product='enroute',company=None)[1],[])
 def test_not_paid_does_not_issue(self):
  for opts in [{'allow':False},{'status':'incomplete'}]:self.assertEqual(self.provision(**opts)[:2],(None,[]))
 def test_missing_or_ambiguous_owner_does_not_assign(self):
  for owners in ([],[ns(id='owner',enabled=False)],[ns(id='one',enabled=True),ns(id='two',enabled=True)]):self.assertEqual(self.provision(owners=owners)[1],[])
 def test_existing_license_does_not_add_seat_again(self):
  existing=ns(id=99,expires=now,seat_count=3);self.assertEqual(self.provision(existing=existing)[1],[])
if __name__=='__main__':unittest.main(verbosity=2)
