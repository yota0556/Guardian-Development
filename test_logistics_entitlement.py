import ast, sys, types, unittest, datetime as dt
from unittest.mock import patch
from sqlalchemy import create_engine, Column, String, Integer, Boolean, DateTime, ForeignKey
from sqlalchemy.orm import declarative_base, sessionmaker
from apply_guardian_logistics import HELPER
Base=declarative_base()
class Customer(Base):
    __tablename__='customer';id=Column(String,primary_key=True);company_id=Column(String);role=Column(String);available=Column(Boolean,default=True)
class License(Base):
    __tablename__='license';id=Column(Integer,primary_key=True);product=Column(String);company_id=Column(String);customer_id=Column(String);seat_count=Column(Integer,default=1);revoked=Column(Boolean,default=False);suspended=Column(Boolean,default=False);expires=Column(DateTime)
class Assignment(Base):
    __tablename__='assignment';license_id=Column(Integer,ForeignKey('license.id'),primary_key=True);customer_id=Column(String,ForeignKey('customer.id'),primary_key=True)
class TestEntitlement(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine('sqlite://');Base.metadata.create_all(self.engine);self.s=sessionmaker(bind=self.engine)()
        self.s.add_all([Customer(id='owner',company_id='co',role='owner'),Customer(id='worker',company_id='co',role='member'),Customer(id='other',company_id='other',role='member'),Customer(id='person')]);self.s.commit()
        License.query=self.s.query(License);Assignment.query=self.s.query(Assignment)
        modules={'licensing':types.SimpleNamespace(License=License,Assignment=Assignment,now=dt.datetime.now),'accounts':types.SimpleNamespace(Customer=Customer,account_available=lambda u:bool(u and u.available)),'financial_access':types.SimpleNamespace(exclude_financially_restricted_licenses=lambda q,m:q)}
        self.mock=patch.dict(sys.modules,modules);self.mock.start();self.addCleanup(self.mock.stop);self.addCleanup(self.s.close)
        ns={'db':types.SimpleNamespace(session=self.s)};exec(HELPER,ns);self.entitled=ns['logistics_entitled']
    def has(self,id,slug):return self.entitled(self.s.get(Customer,id),slug)
    def test_personal_exact(self):
        self.s.add_all([License(id=1,product=None,customer_id='person'),License(id=2,product='entrak',customer_id='person')]);self.s.commit();self.assertFalse(self.has('person','enroute'));self.assertFalse(self.has('person','entrak'))
        self.s.add(License(id=3,product='enroute',customer_id='person'));self.s.commit();self.assertTrue(self.has('person','enroute'));self.assertFalse(self.has('person','entrak'))
        self.s.get(License,3).revoked=True;self.s.commit();self.assertFalse(self.has('person','enroute'))
    def test_company_seat(self):
        self.s.add(License(id=1,product='entrak',company_id='co',seat_count=1));self.s.commit();self.assertFalse(self.has('owner','entrak'))
        self.s.add(Assignment(license_id=1,customer_id='owner'));self.s.commit();self.assertTrue(self.has('owner','entrak'));self.assertFalse(self.has('worker','entrak'));self.assertFalse(self.has('owner','enroute'))
        self.s.get(License,1).seat_count=2;self.s.add(Assignment(license_id=1,customer_id='worker'));self.s.commit();self.assertTrue(self.has('owner','entrak'));self.assertTrue(self.has('worker','entrak'));self.assertFalse(self.has('other','entrak'))
        self.s.get(License,1).seat_count=1;self.s.commit();self.assertFalse(self.has('worker','entrak'))
        self.s.get(License,1).seat_count=2;self.s.delete(self.s.get(Assignment,(1,'owner')));self.s.commit();self.assertFalse(self.has('worker','entrak'))
    def test_own_product_and_expiry(self):
        self.s.add_all([License(id=1,product='enroute',company_id='co'),License(id=2,product='entrak',company_id='co',expires=dt.datetime(2000,1,1))]);self.s.add_all([Assignment(license_id=1,customer_id='owner'),Assignment(license_id=2,customer_id='owner')]);self.s.commit();self.assertFalse(self.has('owner','entrak'));self.assertFalse(self.has('owner','enroute'))
if __name__=='__main__':unittest.main()
