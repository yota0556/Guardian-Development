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