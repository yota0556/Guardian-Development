from datetime import datetime

from flask import (
    abort,
    request,
    render_template,
    redirect,
    url_for,
    flash
)

from flask_login import login_required, current_user

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from management import db, admin

from legal import (
    LegalDocument,
    LegalAudit,
    DOCUMENT_TYPES,
    current_documents,
    content_hash,
    record_legal_action,
    now
)


def legal_actor():

    return (
        str(current_user.get_id()),
        str(
            getattr(current_user, 'username', None)
            or current_user.get_id()
        )[:150]
    )


def legal_publication_lock():

    db.session.execute(
        text('SELECT pg_advisory_xact_lock(714209832)')
    )


def legal_form_values():

    document_type = request.form.get(
        'document_type', ''
    ).strip()

    version = request.form.get(
        'version', ''
    ).strip()

    title = request.form.get(
        'title', ''
    ).strip()

    content = request.form.get(
        'content', ''
    ).strip()

    change_summary = request.form.get(
        'change_summary', ''
    ).strip()

    requires_acceptance = (
        request.form.get('requires_acceptance') == '1'
    )

    if document_type not in DOCUMENT_TYPES:
        raise ValueError('Invalid document type.')

    if not version or len(version) > 30:
        raise ValueError('Enter a valid version.')

    if not title or len(title) > 200:
        raise ValueError('Enter a valid document title.')

    if not content or len(content) > 250000:
        raise ValueError('Enter valid document content.')

    if len(change_summary) > 10000:
        raise ValueError('Change summary is too long.')

    return {
        'document_type': document_type,
        'version': version,
        'title': title,
        'content': content,
        'content_hash': content_hash(content),
        'change_summary': change_summary,
        'requires_acceptance': requires_acceptance
    }


# =========================================================
# Legal dashboard
# =========================================================

@admin.get('/legal')
@login_required
def legal_dashboard():

    documents = (
        LegalDocument.query
        .order_by(
            LegalDocument.document_type,
            LegalDocument.created_at.desc()
        )
        .all()
    )

    audit_records = (
        LegalAudit.query
        .order_by(LegalAudit.created_at.desc())
        .limit(25)
        .all()
    )

    return render_template(
        'admin_legal.html',
        documents=documents,
        active_documents=current_documents(),
        document_types=DOCUMENT_TYPES,
        audit_records=audit_records
    )


# =========================================================
# Create draft
# =========================================================

@admin.route('/legal/new', methods=['GET', 'POST'])
@login_required
def legal_new():

    if request.method == 'POST':

        try:

            values = legal_form_values()

            actor_id, actor_name = legal_actor()

            document = LegalDocument(
                **values,
                status='draft',
                created_by=actor_id
            )

            db.session.add(document)
            db.session.flush()

            record_legal_action(
                actor_id=actor_id,
                actor_name=actor_name,
                action='draft_created',
                document_id=document.id,
                details={
                    'version': document.version,
                    'document_type': document.document_type
                }
            )

            db.session.commit()

            flash('Legal document draft created.', 'success')

            return redirect(
                url_for(
                    'admin.legal_edit',
                    document_id=document.id
                )
            )

        except ValueError as exc:

            db.session.rollback()
            flash(str(exc), 'error')

        except IntegrityError:

            db.session.rollback()

            flash(
                'This document version already exists.',
                'error'
            )

    return render_template(
        'admin_legal_edit.html',
        document=None,
        document_types=DOCUMENT_TYPES
    )


# =========================================================
# Edit draft
# =========================================================

@admin.route(
    '/legal/<int:document_id>/edit',
    methods=['GET', 'POST']
)
@login_required
def legal_edit(document_id):

    if request.method == 'POST':

        document = (
            LegalDocument.query
            .filter_by(id=document_id)
            .with_for_update()
            .first_or_404()
        )

        if document.status != 'draft':
            abort(409)

        try:

            values = legal_form_values()

            previous_hash = document.content_hash

            for key, value in values.items():
                setattr(document, key, value)

            actor_id, actor_name = legal_actor()

            record_legal_action(
                actor_id=actor_id,
                actor_name=actor_name,
                action='draft_updated',
                document_id=document.id,
                details={
                    'previous_hash': previous_hash,
                    'new_hash': document.content_hash
                }
            )

            db.session.commit()

            flash('Legal document draft updated.', 'success')

            return redirect(
                url_for(
                    'admin.legal_edit',
                    document_id=document.id
                )
            )

        except ValueError as exc:

            db.session.rollback()
            flash(str(exc), 'error')

        except IntegrityError:

            db.session.rollback()

            flash(
                'This document version already exists.',
                'error'
            )

    document = db.get_or_404(
        LegalDocument,
        document_id
    )

    if document.status != 'draft':

        return redirect(
            url_for(
                'admin.legal_preview',
                document_id=document.id
            )
        )

    return render_template(
        'admin_legal_edit.html',
        document=document,
        document_types=DOCUMENT_TYPES
    )


# =========================================================
# Preview document
# =========================================================

@admin.get('/legal/<int:document_id>/preview')
@login_required
def legal_preview(document_id):

    document = db.get_or_404(
        LegalDocument,
        document_id
    )

    return render_template(
        'admin_legal_preview.html',
        document=document
    )


# =========================================================
# Publish document
# =========================================================

@admin.post('/legal/<int:document_id>/publish')
@login_required
def legal_publish(document_id):

    try:

        legal_publication_lock()

        document = (
            LegalDocument.query
            .filter_by(id=document_id)
            .with_for_update()
            .first_or_404()
        )

        if document.status != 'draft':

            raise ValueError(
                'Only draft documents can be published.'
            )

        if not document.verify_content():

            raise ValueError(
                'Document content verification failed.'
            )

        if request.form.get('confirm_publish') != '1':

            raise ValueError(
                'You must confirm publication.'
            )

        timestamp = now()

        effective_value = request.form.get(
            'effective_at', ''
        ).strip()

        if effective_value:

            try:

                effective_at = datetime.strptime(
                    effective_value,
                    '%Y-%m-%dT%H:%M'
                )

            except ValueError:

                raise ValueError(
                    'Invalid effective date.'
                )

            if effective_at < timestamp:

                raise ValueError(
                    'Scheduled effective dates must be in the future.'
                )

        else:

            effective_at = timestamp

        latest = (
            LegalDocument.query
            .filter(
                LegalDocument.document_type
                == document.document_type,

                LegalDocument.status.in_(
                    ('published', 'superseded')
                )
            )
            .order_by(
                LegalDocument.effective_at.desc()
            )
            .first()
        )

        if latest:

            if effective_at <= latest.effective_at:

                raise ValueError(
                    'The effective date must be later than '
                    'the most recently published version.'
                )

        else:

            if not document.requires_acceptance:

                raise ValueError(
                    'The initial document version must '
                    'require acceptance or acknowledgment.'
                )

        actor_id, actor_name = legal_actor()

        document.status = 'published'
        document.published_at = timestamp
        document.effective_at = effective_at
        document.published_by = actor_id

        record_legal_action(
            actor_id=actor_id,
            actor_name=actor_name,
            action='document_published',
            document_id=document.id,
            details={
                'version': document.version,
                'content_hash': document.content_hash,
                'effective_at': effective_at.isoformat(),
                'requires_acceptance':
                    document.requires_acceptance
            }
        )

        db.session.commit()

        flash(
            'Legal document published successfully.',
            'success'
        )

    except ValueError as exc:

        db.session.rollback()
        flash(str(exc), 'error')

    except IntegrityError:

        db.session.rollback()

        flash(
            'Publication failed due to a database conflict.',
            'error'
        )

    return redirect(
        url_for(
            'admin.legal_preview',
            document_id=document_id
        )
    )

@admin.get('/legal/acceptances')
@login_required
def legal_acceptances():
    import csv
    import io
    from flask import Response
    from accounts import Customer, Company
    from legal import (LegalAcceptance, CompanyLegalAcceptance,
                       required_documents, legal_acceptance_enabled)

    timestamp = now()
    active = current_documents(at=timestamp)
    required = required_documents(at=timestamp)
    ready = (len(active) == len(DOCUMENT_TYPES)
             and len(required) == len(DOCUMENT_TYPES)
             and all(d.verify_content() for d in list(active.values()) + required))
    customers = Customer.query.order_by(Customer.username, Customer.id).all()
    companies = {c.id: c.name for c in Company.query.all()}
    names = {c.id: c.username for c in customers}
    personal = {}
    company = {}
    for record in LegalAcceptance.query.order_by(LegalAcceptance.accepted_at.desc()):
        personal.setdefault(record.customer_id, []).append(record)
    for record in CompanyLegalAcceptance.query.order_by(CompanyLegalAcceptance.accepted_at.desc()):
        company.setdefault(record.company_id, []).append(record)
    rows = []
    counts = dict(complete=0, partial=0, pending=0, unavailable=0)
    for user in customers:
        p = personal.get(user.id, [])
        c = company.get(user.company_id, [])
        checks = []
        for doc in required:
            for scope, records in [('Personal', p), ('Company', c)]:
                if scope == 'Company' and (not user.company_id or doc.document_type == 'privacy'):
                    continue
                match = next((r for r in records if r.document_id == doc.id and r.document_hash == doc.content_hash), None)
                checks.append(dict(scope=scope, doc=doc, record=match))
        accepted = sum(x['record'] is not None for x in checks)
        status = ('unavailable' if not ready else 'complete' if accepted == len(checks)
                  else 'partial' if accepted else 'pending')
        counts[status] += 1
        rows.append(dict(user=user, company=companies.get(user.company_id, ''),
                         personal=p, company_history=c, checks=checks, status=status))
    q = request.args.get('q', '').strip()[:254]
    status = request.args.get('status', '')
    filtered = [r for r in rows if (not status or r['status'] == status)
                and q.casefold() in ' '.join([r['user'].name, r['user'].username,
                                              r['user'].email, r['company']]).casefold()]
    if request.args.get('export') == 'csv':
        output = io.StringIO()
        writer = csv.writer(output)
        def safe(value):
            value = str(value or '')
            return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')) else value
        writer.writerow(['Account ID', 'Username', 'Company', 'Account status', 'Scope', 'Document', 'Version', 'Accepted UTC', 'Hash', 'Accepted by', 'Source / role'])
        for r in filtered:
            u = r['user']
            history = [('Personal', a) for a in r['personal']] + [('Company', a) for a in r['company_history']]
            for scope, a in history or [('', None)]:
                writer.writerow([safe(v) for v in [u.id, u.username, r['company'], r['status'], scope,
                    a.document.title if a else '', a.document.version if a else '',
                    a.accepted_at.isoformat() + 'Z' if a else '', a.document_hash if a else '',
                    (names.get(a.accepted_by, a.accepted_by) if scope == 'Company' else u.username) if a else '',
                    (a.representative_role if scope == 'Company' else a.source) if a else '']])
        response = Response(output.getvalue(), mimetype='text/csv')
        response.headers['Content-Disposition'] = 'attachment; filename=legal-acceptances.csv'
    else:
        response = Response(render_template('admin_legal_acceptances.html', rows=filtered,
            counts=counts, total=len(rows), active=active, required=required, ready=ready,
            enabled=legal_acceptance_enabled(), timestamp=timestamp, names=names, q=q, status=status))
    response.headers['Cache-Control'] = 'no-store'
    return response
