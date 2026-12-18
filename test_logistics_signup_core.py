"""Dependency-light tests of the actual onboarding module with fake Flask/DB boundary."""
import importlib.util, sys, unittest, types, time, pathlib, datetime
from unittest.mock import patch, MagicMock
from jinja2 import Environment, FileSystemLoader
ROOT=pathlib.Path(__file__).resolve().parent
class HTTPError(Exception): pass
class Response:
    def __init__(self, data, status=200): self.data=data; self.status_code=status; self.headers={}
class Query:
    def __init__(self, records=()): self.records=records; self.filters={}
    def filter_by(self, **kw):
        return Query([r for r in self.records if all(getattr(r,k,None)==v for k,v in kw.items())])
    def all(self): return list(self.records)
    def first(self): return next(iter(self.records),None)
class Blueprint:
    def get(self,*args,**kwargs): return lambda f:f
class Limiter:
    def limit(self,*args,**kwargs): return lambda f:f

def ns(**kwargs): return types.SimpleNamespace(**kwargs)
def mod(name, **kwargs): m=types.ModuleType(name);m.__dict__.update(kwargs);return m
def redirect(url, code=302): return Response(url, code)
def url_for(name, **kw): return '/'+name+'?'+('&'.join(str(k)+'='+str(v) for k,v in kw.items()))
def abort(code): raise HTTPError(code)
flask=mod('flask',g=ns(customer=None),session={},request=ns(form={},args={},endpoint='accounts.billing_success'),redirect=redirect,url_for=url_for,render_template=lambda t,**kw:(t,kw),abort=abort,current_app=ns(config={'GUARDIAN_PAYMENT_PROCESSING_READY':True}),make_response=lambda r:Response(r))
license_model=ns(query=Query()); account_model=ns(query=Query()); price_model=ns(); checkout_model=ns(); company=ns(); entitled=MagicMock(return_value=False)
modules={'flask':flask,'accounts':mod('accounts',accounts=Blueprint(),Company=company,account_available=lambda u:bool(u and u.enabled)),'management':mod('management',db=ns(session=ns(get=lambda *a:company)),limiter=Limiter()),'billing':mod('billing',BillingAccount=account_model,BillingPrice=price_model,BillingCheckout=checkout_model),'billing_checkout':mod('billing_checkout',customer_available_plans=lambda *a:[ns(product='enroute'),ns(product='entrak'),ns(product='tsp')]),'company_billing':mod('company_billing',company_available_plans=lambda *a:[{'price':ns(product='entrak')},{'price':ns(product='enroute')}],company_payment_processing_ready=lambda:True),'application_entitlement':mod('application_entitlement',application_entitled=entitled,entitlement_message=lambda *a:'test denial'),'licensing':mod('licensing',License=license_model,now=lambda:datetime.datetime(2026,12,18)), 'legal_enforcement':mod('legal_enforcement',requirements=lambda u:([],[]),legal_acceptance_enabled=lambda:False,LegalAcceptanceError=ValueError)}
with patch.dict(sys.modules,modules):
 spec=importlib.util.spec_from_file_location('signup_under_test',ROOT/'logistics_signup.py'); m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class SignupTests(unittest.TestCase):
    def setUp(self):
        flask.session.clear();flask.request.form={};flask.request.args={};entitled.return_value=False;license_model.query=Query();account_model.query=Query()
        self.personal=ns(id='p',company_id=None,role='member',enabled=True)
        self.owner=ns(id='o',company_id='c',role='owner',enabled=True)
        self.employee=ns(id='e',company_id='c',role='member',enabled=True)
    def test_scope(self):
        self.assertTrue(m.purchase_scope(self.personal,'enroute'));self.assertFalse(m.purchase_scope(self.personal,'entrak'));self.assertTrue(m.purchase_scope(self.owner,'entrak'));self.assertFalse(m.purchase_scope(self.owner,'enroute'));self.assertFalse(m.purchase_scope(self.employee,'entrak'));self.assertFalse(m.purchase_scope(ns(enabled=False),'enroute'))
    def test_safe_return(self):
        self.assertEqual(m.app_url('entrak','subscribed'),'https://entrak.guardiandevelopment.net/account.html#guardian_subscribed=1')
        for product,event in [('https://evil.invalid','resume'),('enroute','//evil.invalid')]:
            with self.assertRaises(ValueError):m.app_url(product,event)
    def test_context_binds_account_and_expires(self):
        m.remember('enroute',self.personal,True,'CODE');self.assertTrue(m.valid_context('enroute',self.personal));self.assertIsNone(m.valid_context('enroute',self.owner));self.assertIsNone(m.valid_context('entrak',self.personal));flask.session[m.CONTEXT]['enroute']['at']=time.time()-m.TTL-1;self.assertIsNone(m.valid_context('enroute',self.personal))
    def test_checkout_marker_and_product_validation(self):
        m.remember('enroute',self.personal,True);flask.request.form={'app_signup':'enroute'};self.assertTrue(m.checkout_context(self.personal,ns(product='enroute'),'enroute'))
        with self.assertRaises(HTTPError):m.checkout_context(self.personal,ns(product='entrak'),'enroute')
        with self.assertRaises(HTTPError):m.checkout_context(self.employee,ns(product='enroute'),'enroute')
        entitled.return_value=True
        with self.assertRaises(HTTPError):m.checkout_context(self.personal,ns(product='enroute'),'enroute')
        flask.request.form={};self.assertFalse(m.checkout_context(self.personal,ns(product='entrak'),'enroute'))
    def test_no_duplicate_for_restricted_license(self):
        m.remember('entrak',self.owner,True);flask.request.form={'app_signup':'entrak'};license_model.query=Query([ns(product='entrak',company_id='c',customer_id=None,revoked=False,suspended=True,expires=None)])
        with self.assertRaises(HTTPError):m.checkout_context(self.owner,ns(product='entrak'),'entrak')
    def test_actual_catalog_filtered(self):
        with patch.dict(sys.modules,modules):
            flask.g.customer=self.personal;r=m.logistics_subscribe('enroute');self.assertEqual([p.product for p in r.data[1]['plans']],['enroute'])
            flask.g.customer=self.owner;r=m.logistics_subscribe('entrak');self.assertEqual([p.product for p in r.data[1]['plans']],['entrak'])
            flask.g.customer=self.employee;r=m.logistics_subscribe('entrak');self.assertEqual(r.data[1]['plans'],[])
    def test_pending_not_authorized(self):
        m.remember('entrak',self.owner,True);checkout=ns(id=1,status='awaiting_payment',license_id=None,stripe_session_id='cs_1');m.mark_checkout('entrak',self.owner,checkout);r=m.success_response(self.owner,checkout,ns(product='entrak'));self.assertEqual(r.status_code,200);self.assertFalse(r.data[1]['complete']);self.assertFalse(r.data[1]['entitled']);entitled.return_value=True;r=m.success_response(self.owner,checkout,ns(product='entrak'));self.assertEqual(r.status_code,200)
    def test_verified_complete_redirect_only_when_entitled(self):
        m.remember('entrak',self.owner,True);checkout=ns(id=1,status='completed',license_id=99,stripe_session_id='cs_1');m.mark_checkout('entrak',self.owner,checkout);r=m.success_response(self.owner,checkout,ns(product='entrak'));self.assertEqual(r.status_code,200);entitled.return_value=True;r=m.success_response(self.owner,checkout,ns(product='entrak'));self.assertEqual(r.status_code,303);self.assertEqual(r.data,m.app_url('entrak','subscribed'));self.assertIsNone(m.success_response(self.employee,checkout,ns(product='entrak')));self.assertIsNone(m.success_response(self.owner,ns(id=2),ns(product='entrak')))
    def test_desktop_sdk_return_code(self):
        m.remember('enroute',self.personal,False,'AAAA-BBBB');self.assertEqual(m.continuation('enroute',self.personal),('/accounts.application_authorize?code=AAAA-BBBB',False))
    def test_tsp_scope_and_catalog(self):
        self.assertTrue(m.purchase_scope(self.personal,'tsp'))
        self.assertFalse(m.purchase_scope(self.owner,'tsp'))
        self.assertFalse(m.purchase_scope(self.employee,'tsp'))
        with patch.dict(sys.modules,modules):
            flask.g.customer=self.personal;r=m.logistics_subscribe('tsp');self.assertEqual([p.product for p in r.data[1]['plans']],['tsp'])
            flask.g.customer=self.owner;r=m.logistics_subscribe('tsp');self.assertFalse(r.data[1]['allowed']);self.assertEqual(r.data[1]['plans'],[])
    def test_tsp_requires_bound_checkout_context_and_product(self):
        m.remember('tsp',self.personal,True,'AAAA-BBBB');flask.request.form={'app_signup':'tsp'}
        self.assertTrue(m.checkout_context(self.personal,ns(product='tsp'),'tsp'))
        for user,price,product in [(self.personal,ns(product='enroute'),'enroute'),(self.owner,ns(product='tsp'),'tsp')]:
            with self.assertRaises(HTTPError):m.checkout_context(user,price,product)
        license_model.query=Query([ns(product=None,company_id=None,customer_id='p',revoked=False,suspended=True,expires=None)])
        with self.assertRaises(HTTPError):m.checkout_context(self.personal,ns(product='tsp'),'tsp')
    def test_tsp_payment_return_never_grants_license(self):
        m.remember('tsp',self.personal,True,'AAAA-BBBB')
        checkout=ns(id=17,status='awaiting_payment',license_id=None,stripe_session_id='cs_test')
        m.mark_checkout('tsp',self.personal,checkout)
        r=m.success_response(self.personal,checkout,ns(product='tsp'));self.assertFalse(r.data[1]['complete'])
        entitled.return_value=True;r=m.success_response(self.personal,checkout,ns(product='tsp'));self.assertEqual(r.status_code,200)
        checkout.status='completed';checkout.license_id=99;entitled.return_value=False
        r=m.success_response(self.personal,checkout,ns(product='tsp'));self.assertEqual(r.status_code,200)
        entitled.return_value=True;r=m.success_response(self.personal,checkout,ns(product='tsp'));self.assertEqual(r.status_code,303)
        self.assertEqual(r.data,'https://www.guardiandevelopment.net/account/subscribe/tsp?desktop_event=subscribed')
        self.assertIsNone(m.success_response(self.owner,checkout,ns(product='tsp')))
    def test_tsp_desktop_context_from_direct_billing(self):
        with patch.dict(sys.modules,modules):
            flask.g.customer=self.personal;flask.request.args={'desktop':'1'};m.logistics_subscribe('tsp')
            self.assertTrue(m.valid_context('tsp',self.personal)['browser'])
            self.assertEqual(m.continuation('tsp',self.personal),(m.app_url('tsp','subscribed'),True))
    def test_templates_parse(self):
        env=Environment(loader=FileSystemLoader(ROOT/'templates'))
        for name in ('logistics_subscribe.html','logistics_checkout_status.html','application_authorize.html','customer_register.html','customer_login.html'):env.parse((ROOT/'templates'/name).read_text())
if __name__=='__main__':unittest.main(verbosity=2)
