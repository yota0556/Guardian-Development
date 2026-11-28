"""Initial customer identity foundation; independent of Flask-Login admin."""
import os, secrets, hashlib, re, smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from flask import Blueprint, request, render_template, redirect, url_for, session, flash, abort, g
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy.exc import IntegrityError
from management import db, limiter

accounts = Blueprint('accounts', __name__, url_prefix='/account')
def now(): return datetime.now(timezone.utc).replace(tzinfo=None)
class Company(db.Model):
    __tablename__='customer_company'
    id=db.Column(db.String(32),primary_key=True,default=lambda:secrets.token_hex(16))
    name=db.Column(db.String(150),nullable=False)
class Customer(db.Model):
    __tablename__='customer_account'
    id=db.Column(db.String(32),primary_key=True,default=lambda:secrets.token_hex(16))
    scope=db.Column(db.String(32),nullable=False,default='personal')
    company_id=db.Column(db.String(32),db.ForeignKey('customer_company.id'))
    username=db.Column(db.String(80),nullable=False)
    email=db.Column(db.String(254),nullable=False,unique=True)
    name=db.Column(db.String(150),nullable=False)
    password=db.Column(db.String(300),nullable=False)
    role=db.Column(db.String(20),nullable=False,default='member')
    verified=db.Column(db.Boolean,nullable=False,default=False)
    enabled=db.Column(db.Boolean,nullable=False,default=True)
    __table_args__=(db.UniqueConstraint('scope','username'),db.CheckConstraint("(company_id IS NULL AND scope = 'personal' AND role = 'member') OR (company_id IS NOT NULL AND scope = company_id AND role IN ('owner','admin','member'))"),)
class CustomerSession(db.Model):
    id=db.Column(db.String(64),primary_key=True)
    customer_id=db.Column(db.String(32),db.ForeignKey('customer_account.id'),nullable=False,index=True)
    expires=db.Column(db.DateTime,nullable=False)
class CustomerToken(db.Model):
    id=db.Column(db.String(64),primary_key=True)
    customer_id=db.Column(db.String(32),db.ForeignKey('customer_account.id'),nullable=False,index=True)
    purpose=db.Column(db.String(20),nullable=False)
    expires=db.Column(db.DateTime,nullable=False)
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def send_link(user,purpose):
    raw=secrets.token_urlsafe(32)
    db.session.add(CustomerToken(id=digest(raw),customer_id=user.id,purpose=purpose,expires=now()+timedelta(hours=1)))
    db.session.commit()
    base=os.environ['CUSTOMER_PUBLIC_URL'].rstrip('/')
    if not base.startswith('https://'): raise ValueError('HTTPS public URL required')
    msg=EmailMessage(); msg['From']=os.environ['SMTP_FROM']; msg['To']=user.email; msg['Subject']='Guardian account '+purpose
    msg.set_content(base+url_for('accounts.token',raw=raw)+(('\nCompany ID: '+user.company_id) if user.company_id else ''))
    with smtplib.SMTP_SSL(os.environ['SMTP_HOST'],int(os.getenv('SMTP_PORT','465')),timeout=15) as smtp:
        smtp.login(os.environ['SMTP_USERNAME'],os.environ['SMTP_PASSWORD']); smtp.send_message(msg)
def try_send(user,purpose):
    try: send_link(user,purpose)
    except Exception:
        from flask import current_app
        current_app.logger.error('Customer email delivery failed')
        return False
    return True
@accounts.before_request
def load():
    g.customer=None
    raw=session.get('customer_session')
    if raw:
        s=db.session.get(CustomerSession,digest(raw))
        if s and s.expires>now():
            u=db.session.get(Customer,s.customer_id)
            if u and u.enabled and u.verified: g.customer=u
@accounts.after_request
def no_cache(resp):
    resp.headers['Cache-Control']='no-store'; return resp
@accounts.route('/register',methods=['GET','POST'])
@limiter.limit('5 per minute')
def register():
    if request.method=='POST':
        f=request.form; username=f.get('username','').strip().lower(); email=f.get('email','').strip().lower(); name=f.get('name','').strip(); pw=f.get('password',''); company=f.get('company','').strip()
        if not re.fullmatch(r'[a-z0-9_.-]{3,80}',username) or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or len(email)>254 or not 1<=len(name)<=150 or not 12<=len(pw)<=256 or len(company)>150:
            flash('Check your details. Password must be 12–256 characters.'); return render_template('customer_register.html'),400
        c=None
        if company:
            c=Company(name=company); db.session.add(c); db.session.flush()
        u=Customer(username=username,email=email,name=name,password=generate_password_hash(pw),scope=c.id if c else 'personal',company_id=c.id if c else None,role='owner' if c else 'member')
        db.session.add(u)
        try: db.session.commit()
        except IntegrityError:
            db.session.rollback(); flash('Unable to register with these details.'); return render_template('customer_register.html'),400
        try_send(u,'verify'); flash('Check your email to verify your account. Use resend if needed.'); return redirect(url_for('accounts.signin'))
    return render_template('customer_register.html')
@accounts.route('/login',methods=['GET','POST'])
@limiter.limit('5 per minute; 30 per hour')
def signin():
    if request.method=='POST':
        scope=request.form.get('company_id','').strip().lower() or 'personal'; ident=request.form.get('identity','').strip().lower(); pw=request.form.get('password','')
        u=Customer.query.filter_by(scope=scope).filter(db.or_(Customer.username==ident,Customer.email==ident)).first()
        if u and len(pw)<=256 and check_password_hash(u.password,pw) and u.enabled and u.verified:
            raw=secrets.token_urlsafe(32); db.session.add(CustomerSession(id=digest(raw),customer_id=u.id,expires=now()+timedelta(days=7))); db.session.commit(); session['customer_session']=raw; return redirect(url_for('accounts.dashboard'))
        flash('Invalid credentials or account unavailable. Verify your email before signing in.')
    return render_template('customer_login.html')
@accounts.route('/recover',methods=['GET','POST'])
@limiter.limit('3 per minute; 10 per hour')
def recover():
    if request.method=='POST':
        u=Customer.query.filter_by(email=request.form.get('email','').strip().lower(),enabled=True).first()
        if u: try_send(u,'reset' if u.verified else 'verify')
        flash('If the account is eligible, an email will be sent.'); return redirect(url_for('accounts.signin'))
    return render_template('customer_recover.html')
@accounts.route('/token/<raw>',methods=['GET','POST'])
@limiter.limit('10 per minute')
def token(raw):
    t=db.session.get(CustomerToken,digest(raw))
    if not t or t.expires<=now(): abort(404)
    u=db.session.get(Customer,t.customer_id)
    if not u or not u.enabled: abort(404)
    if request.method=='POST':
        if t.purpose=='reset':
            pw=request.form.get('password','')
            if not 12<=len(pw)<=256: abort(400)
            u.password=generate_password_hash(pw); CustomerSession.query.filter_by(customer_id=u.id).delete()
        else: u.verified=True
        CustomerToken.query.filter_by(customer_id=u.id,purpose=t.purpose).delete(); db.session.commit(); flash('Account updated. Please sign in.'); return redirect(url_for('accounts.signin'))
    return render_template('customer_token.html',purpose=t.purpose)
@accounts.get('/')
def dashboard():
    if not g.customer: return redirect(url_for('accounts.signin'))
    return render_template('customer_dashboard.html',u=g.customer,company=db.session.get(Company,g.customer.company_id) if g.customer.company_id else None)
@accounts.post('/logout')
def logout():
    raw=session.pop('customer_session',None)
    if raw: CustomerSession.query.filter_by(id=digest(raw)).delete(); db.session.commit()
    return redirect(url_for('accounts.signin'))
