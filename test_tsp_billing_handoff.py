"""Actual handoff functions, real signed tickets + SQLite, mocked Flask boundary.
SQLite does not exercise PostgreSQL locking or real HTTP cookie/CSRF handling.
"""
import hashlib
import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from sqlalchemy import Column, String, Boolean, DateTime, create_engine
from sqlalchemy.orm import declarative_base, scoped_session, sessionmaker

Base = declarative_base()
class Customer(Base):
    __tablename__ = 'customer'
    id = Column(String, primary_key=True)
    company_id = Column(String, nullable=True)
    role = Column(String)
    enabled = Column(Boolean)
class CustomerSession(Base):
    __tablename__ = 'customer_session'
    id = Column(String, primary_key=True)
    customer_id = Column(String)
    expires = Column(DateTime)
class CustomerToken(Base):
    __tablename__ = 'customer_token'
    id = Column(String, primary_key=True)
    customer_id = Column(String)
    purpose = Column(String)
    expires = Column(DateTime)
class ApplicationSession(Base):
    __tablename__ = 'app_session'
    id = Column(String, primary_key=True)
    customer_id = Column(String)
    device_id = Column(String)
    product = Column(String)
    revoked = Column(Boolean)
    expires = Column(DateTime)
class ApplicationDevice(Base):
    __tablename__ = 'device'
    id = Column(String, primary_key=True)
    customer_id = Column(String)
    enabled = Column(Boolean)

def ns(**kw): return types.SimpleNamespace(**kw)
def mod(name, **kw):
    m = types.ModuleType(name); m.__dict__.update(kw); return m
class HTTPError(Exception):
    def __init__(self, code, **kw): self.code=code
class AccessError(Exception):
    def __init__(self, code, message, status): self.code=code; self.message=message; self.status=status
class LegalError(Exception): pass
class Blueprint:
    def post(self, *_): return lambda f:f
class Response:
    def __init__(self, data, status=200): self.data=data; self.status_code=status; self.headers={}
def abort(code, **kw): raise HTTPError(code, **kw)
def digest(raw): return hashlib.sha256(raw.encode()).hexdigest()
clock = datetime(2026,12,18,12)
engine = create_engine('sqlite://')
Session = scoped_session(sessionmaker(bind=engine))
Base.query = Session.query_property()
app = ns(secret_key='test-only', logger=Mock())
request = ns(headers={}, form={}, endpoint='', method='POST')
cookie = {}
access = Mock(); entitled = Mock(return_value=True); legal = Mock(return_value=None)
flask = mod('flask',abort=abort,current_app=app,redirect=lambda path, status=302:Response(path,status),request=request,session=cookie,url_for=lambda endpoint,**kw:endpoint,make_response=lambda r:r)
modules = {'flask':flask,'accounts':mod('accounts',accounts=Blueprint(),Customer=Customer,CustomerSession=CustomerSession,CustomerToken=CustomerToken,digest=digest,account_available=lambda u:bool(u and u.enabled)), 'management':mod('management',db=ns(session=Session),api=Blueprint(),csrf=ns(exempt=lambda f:f),limiter=ns(limit=lambda *_:lambda f:f)), 'application_access':mod('application_access',verify_application_access=access,ApplicationAccessError=AccessError), 'application_auth':mod('application_auth',application_error=lambda c,m,s:Response({'error':c},s),application_response=lambda data:Response(data)), 'application_licensing':mod('application_licensing',ApplicationSession=ApplicationSession,ApplicationDevice=ApplicationDevice,now=lambda:clock), 'application_entitlement':mod('application_entitlement',application_entitled=entitled),'application_legal':mod('application_legal',application_legal_status=legal), 'legal':mod('legal',LegalAcceptanceError=LegalError)}
with patch.dict(sys.modules,modules):
    spec=importlib.util.spec_from_file_location('handoff_under_test',Path(__file__).with_name('tsp_billing_handoff.py')); handoff=importlib.util.module_from_spec(spec);spec.loader.exec_module(handoff)

class HandoffTests(unittest.TestCase):
    def setUp(self):
        global clock
        clock=datetime(2026,12,18,12)
        Session.remove();Base.metadata.drop_all(engine);Base.metadata.create_all(engine)
        cookie.clear();request.headers={'X-Guardian-Billing-Handoff':'1'};request.form={};request.method='POST';request.endpoint='accounts.tsp_billing_exchange'
        self.user=Customer(id='u',role='member',enabled=True)
        self.device=ApplicationDevice(id='d',customer_id='u',enabled=True)
        self.source=ApplicationSession(id='s',customer_id='u',device_id='d',product='tsp',revoked=False,expires=clock+timedelta(hours=2))
        Session.add_all([self.user,self.device,self.source]);Session.commit()
        access.reset_mock(side_effect=True);access.return_value={'session':self.source,'customer':self.user};entitled.return_value=True;legal.return_value=None
    def tearDown(self): Session.remove()
    def ticket(self):
        r=handoff.tsp_billing_ticket();self.assertEqual(r.status_code,200);self.assertEqual(r.headers['Cache-Control'],'no-store');return r.data['ticket']
    def exchange(self,ticket):
        request.form={'ticket':ticket};return handoff.tsp_billing_exchange()
    def test_single_use_and_scoped_cookie(self):
        ticket=self.ticket();self.assertEqual(CustomerToken.query.count(),1);self.assertNotEqual(CustomerToken.query.first().id,ticket)
        r=self.exchange(ticket);self.assertEqual(r.status_code,303);self.assertEqual(r.data,'accounts.billing_store');self.assertEqual(cookie[handoff.SCOPE_KEY],'s');self.assertEqual(CustomerToken.query.count(),0)
        web=Session.get(CustomerSession,digest(cookie['customer_session']));self.assertEqual(web.customer_id,'u');self.assertEqual(web.expires,clock+timedelta(minutes=30));self.assertNotIn(ticket,str(cookie))
        with self.assertRaises(HTTPError) as ctx:self.exchange(ticket)
        self.assertEqual(ctx.exception.code,401)
    def test_expired_ticket_and_wrong_purpose(self):
        global clock
        ticket=self.ticket();clock+=timedelta(seconds=61)
        with self.assertRaises(HTTPError):self.exchange(ticket)
        clock-=timedelta(seconds=61);CustomerToken.query.first().purpose='reset';Session.commit()
        with self.assertRaises(HTTPError):self.exchange(ticket)
    def test_missing_header_and_tampering(self):
        ticket=self.ticket();request.headers={}
        with self.assertRaises(HTTPError) as ctx:self.exchange(ticket)
        self.assertEqual(ctx.exception.code,403);request.headers={'X-Guardian-Billing-Handoff':'1'}
        with self.assertRaises(HTTPError):self.exchange(ticket+'x')
        self.assertEqual(CustomerToken.query.count(),1)
    def test_revoked_session_device_and_entitlement(self):
        ticket=self.ticket();self.source.revoked=True;Session.commit()
        with self.assertRaises(HTTPError):self.exchange(ticket)
        self.source.revoked=False;self.device.enabled=False;Session.commit()
        with self.assertRaises(HTTPError):self.exchange(ticket)
        self.device.enabled=True;Session.commit();entitled.return_value=False
        with self.assertRaises(HTTPError):self.exchange(ticket)
    def test_non_tsp_and_company_employee_denied(self):
        self.source.product='enroute';Session.commit();self.assertEqual(handoff.tsp_billing_ticket().status_code,403)
        self.source.product='tsp';self.user.company_id='c';Session.commit();self.assertEqual(handoff.tsp_billing_ticket().status_code,403)
        self.user.role='owner';Session.commit();r=self.exchange(self.ticket());self.assertEqual(r.data,'accounts.company_billing_store')
        self.assertFalse(handoff.scope_allows(self.user,'accounts.billing_portal'))
    def test_scope_denies_account_and_cross_company_actions(self):
        self.exchange(self.ticket());web=Session.get(CustomerSession,digest(cookie['customer_session']))
        request.endpoint='accounts.billing_portal';self.assertIsNone(handoff.check_scope(self.user,web))
        for endpoint in ('accounts.settings_password','accounts.two_factor_disable','accounts.application_authorize','accounts.company_billing_portal','accounts.company_dashboard'):
            request.endpoint=endpoint
            with self.assertRaises(HTTPError) as ctx:handoff.check_scope(self.user,web)
            self.assertEqual(ctx.exception.code,403)
        request.method='GET';request.endpoint='accounts.settings';self.assertEqual(handoff.check_scope(self.user,web).data,'accounts.billing_store')
        self.source.revoked=True;Session.commit()
        with self.assertRaises(HTTPError):handoff.check_scope(self.user,web)
        self.assertNotIn('customer_session',cookie)
    def test_reconnect_replaces_only_own_scoped_session(self):
        self.exchange(self.ticket());old=digest(cookie['customer_session']);self.exchange(self.ticket());self.assertIsNone(Session.get(CustomerSession,old));self.assertEqual(CustomerSession.query.count(),1)
        cookie.pop(handoff.SCOPE_KEY)
        with self.assertRaises(HTTPError):self.exchange(self.ticket())
    def test_legal_and_api_denials(self):
        legal.return_value={'error':'legal_acceptance_required'};self.assertEqual(handoff.tsp_billing_ticket().status_code,403)
        access.side_effect=AccessError('session_revoked','Revoked',401);self.assertEqual(handoff.tsp_billing_ticket().status_code,401)
        self.assertEqual(CustomerToken.query.count(),0)
    def test_expiry_capped_at_native_session(self):
        self.source.expires=clock+timedelta(minutes=2);Session.commit();self.exchange(self.ticket());web=Session.get(CustomerSession,digest(cookie['customer_session']));self.assertEqual(web.expires,self.source.expires)
if __name__=='__main__':unittest.main()
