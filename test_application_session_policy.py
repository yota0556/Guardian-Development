import unittest
from types import SimpleNamespace as S
from sqlalchemy import create_engine,text
from sqlalchemy.exc import IntegrityError
from application_session_policy import session_limit,partition_sessions,migrate_session_index

class SessionTests(unittest.TestCase):
    def test_limit(self):
        for bad in (None,False,0,-1,101,'2'):
            self.assertEqual(session_limit({'max_active_sessions':bad}),1)
        self.assertEqual(session_limit({'max_active_sessions':2}),2)
        self.assertEqual(session_limit({}),1)
    def test_device_capacity(self):
        devices={'d1':S(fingerprint='desktop'),'d2':S(fingerprint='phone')}
        a=S(device_id='d1',active=True);b=S(device_id='d2',active=True);c=S(device_id='d3',active=False)
        expired,same,other=partition_sessions([a,c],'phone',devices.get)
        self.assertEqual(expired,[c]);self.assertEqual(same,[]);self.assertEqual(other,[a]);self.assertLess(len(other),2)
        _,same,other=partition_sessions([a,b],'phone',devices.get)
        self.assertEqual(same,[b]);self.assertEqual(other,[a]);self.assertLess(len(other),2)
        _,same,other=partition_sessions([a,b],'third',devices.get)
        self.assertEqual(len(other),2)
    def test_index_migration_preserves_sessions(self):
        e=create_engine('sqlite://')
        with e.begin() as c:
            c.execute(text('CREATE TABLE guardian_application_session (customer_id text, product text, device_id text, revoked boolean)'))
            c.execute(text('CREATE UNIQUE INDEX uq_guardian_active_application_session ON guardian_application_session(customer_id,product) WHERE revoked=false'))
            c.execute(text("INSERT INTO guardian_application_session VALUES ('u','enroute','d1',false)"))
        migrate_session_index(e);migrate_session_index(e)
        with e.begin() as c:
            c.execute(text("INSERT INTO guardian_application_session VALUES ('u','enroute','d2',false)"))
            self.assertEqual(c.execute(text('SELECT count(*) FROM guardian_application_session')).scalar(),2)
        with self.assertRaises(IntegrityError):
            with e.begin() as c:c.execute(text("INSERT INTO guardian_application_session VALUES ('u','enroute','d1',false)"))
        with e.begin() as c:
            c.execute(text("UPDATE guardian_application_session SET revoked=true WHERE device_id='d1'"))
            c.execute(text("INSERT INTO guardian_application_session VALUES ('u','enroute','d1',false)"))
            self.assertEqual(c.execute(text('SELECT count(*) FROM guardian_application_session WHERE revoked=false')).scalar(),2)
if __name__=='__main__':unittest.main()
