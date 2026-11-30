import hashlib

from datetime import datetime, timezone

from management import db


# =========================================================
# Configuration
# =========================================================

DOCUMENT_TYPES = {
    'terms': 'Terms of Service',
    'privacy': 'Privacy Policy',
    'cancellation': 'Cancellation and Refund Policy'
}

DOCUMENT_STATUSES = (
    'draft',
    'published',
    'superseded'
)

ACCEPTANCE_SOURCES = (
    'registration',
    'policy_update',
    'checkout',
    'company_registration',
    'company_policy_update'
)


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def content_hash(content):

    return hashlib.sha256(
        content.encode('utf-8')
    ).hexdigest()


# =========================================================
# Legal document versions
# =========================================================

class LegalDocument(db.Model):

    __tablename__ = 'guardian_legal_document'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    document_type = db.Column(
        db.String(30),
        nullable=False,
        index=True
    )

    version = db.Column(
        db.String(30),
        nullable=False
    )

    title = db.Column(
        db.String(200),
        nullable=False
    )

    content = db.Column(
        db.Text,
        nullable=False
    )

    content_hash = db.Column(
        db.String(64),
        nullable=False
    )

    status = db.Column(
        db.String(20),
        nullable=False,
        default='draft',
        index=True
    )

    requires_acceptance = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    change_summary = db.Column(
        db.Text,
        nullable=False,
        default=''
    )

    created_by = db.Column(
        db.String(100),
        nullable=False
    )

    published_by = db.Column(
        db.String(100)
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        onupdate=now
    )

    published_at = db.Column(
        db.DateTime
    )

    effective_at = db.Column(
        db.DateTime
    )

    superseded_at = db.Column(
        db.DateTime
    )

    __table_args__ = (

        db.UniqueConstraint(
            'document_type',
            'version',
            name='uq_legal_document_version'
        ),

        db.CheckConstraint(
            "document_type IN "
            "('terms', 'privacy', 'cancellation')",
            name='ck_legal_document_type'
        ),

        db.CheckConstraint(
            "status IN "
            "('draft', 'published', 'superseded')",
            name='ck_legal_document_status'
        ),

        db.CheckConstraint(
            "status = 'draft' OR "
            "(published_at IS NOT NULL "
            "AND effective_at IS NOT NULL "
            "AND published_by IS NOT NULL)",
            name='ck_legal_document_publication'
        ),

        db.Index(
            'ix_legal_document_effective',
            'document_type',
            'status',
            'effective_at'
        ),

    )

    @property
    def type_label(self):

        return DOCUMENT_TYPES.get(
            self.document_type,
            self.document_type
        )

    @property
    def is_effective(self):

        return (
            self.status == 'published'
            and self.effective_at is not None
            and self.effective_at <= now()
        )

    @property
    def is_scheduled(self):

        return (
            self.status == 'published'
            and self.effective_at is not None
            and self.effective_at > now()
        )

    @property
    def editable(self):

        return self.status == 'draft'

    def verify_content(self):

        return (
            content_hash(self.content)
            == self.content_hash
        )


# =========================================================
# Customer legal acceptance records
# =========================================================

class LegalAcceptance(db.Model):

    __tablename__ = 'guardian_legal_acceptance'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False,
        index=True
    )

    document_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_legal_document.id'),
        nullable=False,
        index=True
    )

    company_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_company.id'),
        index=True
    )

    acceptance_type = db.Column(
        db.String(20),
        nullable=False
    )

    source = db.Column(
        db.String(30),
        nullable=False
    )

    accepted_at = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        index=True
    )

    document_hash = db.Column(
        db.String(64),
        nullable=False
    )

    ip_address = db.Column(
        db.String(45)
    )

    user_agent = db.Column(
        db.String(500)
    )

    document = db.relationship(
        'LegalDocument',
        lazy='joined'
    )

    __table_args__ = (

        db.UniqueConstraint(
            'customer_id',
            'document_id',
            name='uq_customer_legal_acceptance'
        ),

        db.CheckConstraint(
            "acceptance_type IN "
            "('agreement', 'acknowledgment')",
            name='ck_legal_acceptance_type'
        ),

        db.CheckConstraint(
            "source IN ("
            "'registration', "
            "'policy_update', "
            "'checkout', "
            "'company_registration', "
            "'company_policy_update'"
            ")",
            name='ck_legal_acceptance_source'
        ),

    )


# =========================================================
# Company contractual acceptance
# =========================================================

class CompanyLegalAcceptance(db.Model):

    __tablename__ = 'guardian_company_legal_acceptance'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    company_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_company.id'),
        nullable=False,
        index=True
    )

    accepted_by = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False,
        index=True
    )

    document_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_legal_document.id'),
        nullable=False,
        index=True
    )

    accepted_at = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    document_hash = db.Column(
        db.String(64),
        nullable=False
    )

    representative_role = db.Column(
        db.String(20),
        nullable=False
    )

    ip_address = db.Column(
        db.String(45)
    )

    user_agent = db.Column(
        db.String(500)
    )

    document = db.relationship(
        'LegalDocument',
        lazy='joined'
    )

    __table_args__ = (

        db.UniqueConstraint(
            'company_id',
            'document_id',
            name='uq_company_legal_acceptance'
        ),

        db.CheckConstraint(
            "representative_role IN ('owner', 'admin')",
            name='ck_company_legal_representative'
        ),

    )


# =========================================================
# Legal document audit records
# =========================================================

class LegalAudit(db.Model):

    __tablename__ = 'guardian_legal_audit'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    document_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_legal_document.id'),
        index=True
    )

    actor_id = db.Column(
        db.String(100),
        nullable=False
    )

    actor_name = db.Column(
        db.String(150),
        nullable=False
    )

    action = db.Column(
        db.String(100),
        nullable=False,
        index=True
    )

    details = db.Column(
        db.JSON,
        nullable=False,
        default=dict
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        index=True
    )


# =========================================================
# Document retrieval
# =========================================================

def current_document(document_type, at=None):

    if document_type not in DOCUMENT_TYPES:
        raise ValueError('Invalid legal document type.')

    at = at or now()

    return (
        LegalDocument.query
        .filter(
            LegalDocument.document_type == document_type,
            LegalDocument.status == 'published',
            LegalDocument.effective_at <= at
        )
        .order_by(
            LegalDocument.effective_at.desc(),
            LegalDocument.id.desc()
        )
        .first()
    )


def current_documents(at=None):

    at = at or now()

    documents = {}

    for document_type in DOCUMENT_TYPES:

        document = current_document(
            document_type,
            at=at
        )

        if document:

            documents[document_type] = document

    return documents


def document_version(document_type, version):

    if document_type not in DOCUMENT_TYPES:
        return None

    return (
        LegalDocument.query
        .filter(
            LegalDocument.document_type == document_type,
            LegalDocument.version == version,
            LegalDocument.status.in_(
                ('published', 'superseded')
            )
        )
        .first()
    )


def legal_documents_ready():

    return (
        len(current_documents())
        == len(DOCUMENT_TYPES)
    )


# =========================================================
# Acceptance requirements
# =========================================================

def required_documents(at=None):

    at = at or now()

    documents = []

    for document_type in DOCUMENT_TYPES:

        document = (
            LegalDocument.query
            .filter(
                LegalDocument.document_type == document_type,
                LegalDocument.status.in_(
                    ('published', 'superseded')
                ),
                LegalDocument.requires_acceptance.is_(True),
                LegalDocument.effective_at <= at
            )
            .order_by(
                LegalDocument.effective_at.desc(),
                LegalDocument.id.desc()
            )
            .first()
        )

        if document:

            documents.append(document)

    return documents


def pending_customer_documents(customer_id):

    required = required_documents()

    if not required:
        return []

    document_ids = [
        document.id
        for document in required
    ]

    records = (
        LegalAcceptance.query
        .filter(
            LegalAcceptance.customer_id == customer_id,
            LegalAcceptance.document_id.in_(document_ids)
        )
        .all()
    )

    accepted = {
        record.document_id: record.document_hash
        for record in records
    }

    return [
        document
        for document in required
        if accepted.get(document.id)
        != document.content_hash
    ]


def pending_company_documents(company_id):

    required = [
        document
        for document in required_documents()
        if document.document_type != 'privacy'
    ]

    if not required:
        return []

    document_ids = [
        document.id
        for document in required
    ]

    records = (
        CompanyLegalAcceptance.query
        .filter(
            CompanyLegalAcceptance.company_id == company_id,
            CompanyLegalAcceptance.document_id.in_(
                document_ids
            )
        )
        .all()
    )

    accepted = {
        record.document_id: record.document_hash
        for record in records
    }

    return [
        document
        for document in required
        if accepted.get(document.id)
        != document.content_hash
    ]


def customer_acceptance_complete(customer_id):

    return (
        legal_documents_ready()
        and not pending_customer_documents(customer_id)
    )


def company_acceptance_complete(company_id):

    return (
        legal_documents_ready()
        and not pending_company_documents(company_id)
    )


# =========================================================
# Audit helper
# =========================================================

def record_legal_action(
    actor_id,
    actor_name,
    action,
    document_id=None,
    details=None
):

    record = LegalAudit(
        document_id=document_id,
        actor_id=str(actor_id),
        actor_name=actor_name,
        action=action,
        details=details or {}
    )

    db.session.add(record)

    return record

# =========================================================
# Legal acceptance services
# =========================================================

import os

from flask import request
from sqlalchemy import text


class LegalAcceptanceError(Exception):

    pass


def legal_acceptance_enabled():

    return os.environ.get(
        'GUARDIAN_LEGAL_ACCEPTANCE_ENABLED',
        'false'
    ).strip().lower() in (
        'true',
        '1',
        'yes'
    )


def lock_legal_documents():

    db.session.execute(
        text(
            'SELECT pg_advisory_xact_lock_shared(714209832)'
        )
    )


def registration_legal_documents():

    documents = current_documents()

    if len(documents) != len(DOCUMENT_TYPES):

        return []

    result = [
        documents[document_type]
        for document_type in DOCUMENT_TYPES
    ]

    if not all(
        document.verify_content()
        for document in result
    ):

        raise LegalAcceptanceError(
            'Legal document verification failed.'
        )

    return result


def validate_registration_acceptance(form):

    if not legal_acceptance_enabled():

        return []

    lock_legal_documents()

    documents = registration_legal_documents()

    if not documents:

        raise LegalAcceptanceError(
            'Registration is temporarily unavailable. '
            'Please try again later.'
        )

    if form.get('accept_legal') != '1':

        raise LegalAcceptanceError(
            'You must agree to the Terms of Service '
            'and Cancellation and Refund Policy, '
            'and acknowledge the Privacy Policy.'
        )

    for document in documents:

        submitted_version = form.get(
            f'legal_document_{document.document_type}',
            ''
        )

        submitted_hash = form.get(
            f'legal_hash_{document.document_type}',
            ''
        )

        if (
            submitted_version != str(document.id)
            or submitted_hash != document.content_hash
        ):

            raise LegalAcceptanceError(
                'Our legal documents have changed. '
                'Please review the current versions '
                'before continuing.'
            )

    return documents


def legal_request_metadata():

    # IP addresses are intentionally not collected
    # until trusted proxy handling and retention
    # requirements have been established.

    return {
        'ip_address': None,
        'user_agent': (
            request.headers.get('User-Agent', '')[:500]
            or None
        )
    }


def record_customer_acceptance(
    customer,
    documents,
    source
):

    if source not in ACCEPTANCE_SOURCES:

        raise LegalAcceptanceError(
            'Invalid acceptance source.'
        )

    timestamp = now()

    metadata = legal_request_metadata()

    for document in documents:

        if (
            document.status not in (
                'published',
                'superseded'
            )
            or document.effective_at is None
            or document.effective_at > timestamp
            or not document.verify_content()
        ):

            raise LegalAcceptanceError(
                'Invalid legal document version.'
            )

        existing = (
            LegalAcceptance.query
            .filter_by(
                customer_id=customer.id,
                document_id=document.id
            )
            .first()
        )

        if existing:

            if existing.document_hash != document.content_hash:

                raise LegalAcceptanceError(
                    'Existing legal acceptance '
                    'verification failed.'
                )

            continue

        acceptance = LegalAcceptance(
            customer_id=customer.id,
            document_id=document.id,
            company_id=customer.company_id,
            acceptance_type=(
                'acknowledgment'
                if document.document_type == 'privacy'
                else 'agreement'
            ),
            source=source,
            accepted_at=timestamp,
            document_hash=document.content_hash,
            **metadata
        )

        db.session.add(acceptance)


def record_company_acceptance(
    customer,
    documents
):

    if not customer.company_id:

        raise LegalAcceptanceError(
            'A company account is required.'
        )

    if customer.role not in ('owner', 'admin'):

        raise LegalAcceptanceError(
            'You are not authorized to accept '
            'agreements for this company.'
        )

    timestamp = now()

    metadata = legal_request_metadata()

    for document in documents:

        # Privacy acknowledgment belongs to
        # individual users, not the organization.

        if document.document_type == 'privacy':

            continue

        if (
            document.status not in (
                'published',
                'superseded'
            )
            or document.effective_at is None
            or document.effective_at > timestamp
            or not document.verify_content()
        ):

            raise LegalAcceptanceError(
                'Invalid company legal document.'
            )

        existing = (
            CompanyLegalAcceptance.query
            .filter_by(
                company_id=customer.company_id,
                document_id=document.id
            )
            .first()
        )

        if existing:

            if existing.document_hash != document.content_hash:

                raise LegalAcceptanceError(
                    'Existing company agreement '
                    'verification failed.'
                )

            continue

        acceptance = CompanyLegalAcceptance(
            company_id=customer.company_id,
            accepted_by=customer.id,
            document_id=document.id,
            accepted_at=timestamp,
            document_hash=document.content_hash,
            representative_role=customer.role,
            **metadata
        )

        db.session.add(acceptance)