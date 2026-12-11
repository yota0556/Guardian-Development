"""Isolated SQLite model test of diagnostic and unchanged entitlement paths."""
import importlib.util
import sys
import types
from pathlib import Path
from datetime import datetime, timedelta
from sqlalchemy import create_engine, Column, Integer, String, Boolean, DateTime
from sqlalchemy.orm import declarative_base, scoped_session, sessionmaker

Base = declarative_base()
session = scoped_session(sessionmaker(bind=create_engine('sqlite://')))
Base.query = session.query_property()
now = datetime.utcnow
class Product(Base):
    __tablename__ = 'product'
    slug = Column(String, primary_key=True)
class Customer(Base):
    __tablename__ = 'customer'
    id = Column(String, primary_key=True)
    company_id = Column(String)
    role = Column(String)
    enabled = Column(Boolean, default=True)
class License(Base):
    __tablename__ = 'license'
    id = Column(Integer, primary_key=True)
    product = Column(String)
    customer_id = Column(String)
    company_id = Column(String)
    revoked = Column(Boolean, default=False)
    suspended = Column(Boolean, default=False)
    expires = Column(DateTime)
    seat_count = Column(Integer, default=1)
    billing = Column(Boolean, default=True)
    @property
    def active(self):
        return not self.revoked and not self.suspended and (self.expires is None or self.expires > now())
class Assignment(Base):
    __tablename__ = 'assignment'
    license_id = Column(Integer, primary_key=True)
    customer_id = Column(String, primary_key=True)
Base.metadata.create_all(session.bind)
for name, attrs in {
    'management':dict(db=types.SimpleNamespace(session=session), Product=Product),
    'licensing':dict(License=License,Assignment=Assignment,now=now,licensed=lambda *_: False),
    'accounts':dict(Customer=Customer,account_available=lambda u: bool(u and u.enabled)),
    'financial_access':dict(financial_access_allowed=lambda l:l.billing,exclude_financially_restricted_licenses=lambda q,l:q.filter(l.billing.is_(True)))
}.items():
    module=types.ModuleType(name);vars(module).update(attrs);sys.modules[name]=module
path=Path(sys.argv[1])/'application_entitlement.py'
spec=importlib.util.spec_from_file_location('ent',path);ent=importlib.util.module_from_spec(spec);spec.loader.exec_module(ent)
p=Customer(id='p',role='member');o=Customer(id='o',company_id='c',role='owner');m=Customer(id='m',company_id='c',role='member');x=Customer(id='x',company_id='other',role='owner');session.add_all([p,o,m,x,Product(slug='enroute'),Product(slug='entrak')]);session.commit()
def denial(u, product, expected):
    assert not ent.application_entitled(u,product)
    msg=ent.entitlement_message(u,product)
    assert expected.lower() in msg.lower(), (expected,msg)
def clear():
    session.query(Assignment).delete();session.query(License).delete();session.commit()
def grant(**kwargs):
    l=License(**kwargs);session.add(l);session.commit();return l
def assign(l,u):
    session.add(Assignment(license_id=l.id,customer_id=u.id));session.commit()
denial(p,'enroute','No EnRoute license')
denial(p,'entrak','Account type mismatch')
grant(product='entrak',customer_id=p.id);denial(p,'entrak','belongs to a personal account');clear()
grant(product='enroute',company_id='c');denial(o,'enroute','License account type mismatch');denial(x,'enroute','No EnRoute license');clear()
grant(product='entrak',customer_id=o.id);denial(o,'entrak','License account type mismatch');clear()
grant(product='entrak',company_id='other');denial(o,'entrak','No EnTrak license found for your company');clear()
l=grant(product='entrak',company_id='c',seat_count=2);denial(o,'entrak','not been assigned a seat');assign(l,m);denial(m,'entrak','owner is not assigned');assign(l,o);assert ent.application_entitled(o,'entrak') and ent.application_entitled(m,'entrak');l.seat_count=1;session.commit();denial(o,'entrak','more assigned EnTrak seats');clear()
for changes,expected in [({'expires':now()-timedelta(days=1)},'expired'),({'revoked':True},'revoked'),({'suspended':True},'suspended'),({'billing':False},'billing attention')]:
    grant(product='enroute',customer_id=p.id,**changes);denial(p,'enroute',expected);clear()
grant(product='enroute',customer_id=p.id);assert ent.application_entitled(p,'enroute');p.enabled=False;session.commit();denial(p,'enroute','unavailable');clear()
grant(product='enroute',customer_id=o.id);assert ent.application_entitled(o,'enroute')
assert not ent.application_entitled(None,'entrak')
assert 'unavailable' in ent.entitlement_message(None,'entrak')
print('PASS: exact product, wrong ownership, missing seats, owner seat, capacity, billing, expiry, suspension, revocation, account availability and valid grants.')
