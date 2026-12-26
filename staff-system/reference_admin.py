"""Administrator maintenance of stable staff classification records."""
import hashlib
import hmac
import json
import re
import sqlite3
import uuid

from flask import abort, flash, g, redirect, render_template, request, session, url_for
from db import GROUPS, get_db, normalized, references

STAFF_REFERENCE_COLUMNS = ('department_id', 'position_id', 'location_id', 'employment_type_id', 'status_id')
FIXED_MESSAGE = 'Employment type is limited to the fixed Full-time, Part-time and Internship options.'


def register_reference_admin(app, roles, audit, csrf_token):
    def row_for(reference_id):
        row = get_db().execute('SELECT * FROM reference_values WHERE id=?', (reference_id,)).fetchone()
        if row is None:
            abort(404)
        return dict(row)

    def usage(reference_id):
        return get_db().execute('SELECT count(*) FROM staff WHERE ' +
            ' OR '.join(column + '=?' for column in STAFF_REFERENCE_COLUMNS),
            (reference_id,) * len(STAFF_REFERENCE_COLUMNS)).fetchone()[0]

    def usage_map():
        result = {}
        for row in get_db().execute('SELECT ' + ','.join(STAFF_REFERENCE_COLUMNS) + ' FROM staff'):
            for reference_id in set(row):
                if reference_id is not None:
                    result[reference_id] = result.get(reference_id, 0) + 1
        return result

    def label_error(group, label, exclude_id=None):
        if not 1 <= len(label) <= 100 or not label.isprintable():
            return 'Enter a label of 1 to 100 printable characters.'
        key = normalized(label)
        for row in get_db().execute('SELECT id,code,label FROM reference_values WHERE group_name=?', (group,)):
            if row['id'] != exclude_id and key in (normalized(row['label']), normalized(row['code'])):
                return 'An option with this label or code already exists in the category.'
        return None

    def edit_token(row, action):
        payload = dict(purpose='reference_' + action, row=row, user_id=g.user['id'],
                       csrf=csrf_token(), database_id=app.config['SESSION_DATABASE_ID'])
        key = app.secret_key.encode('utf-8') if isinstance(app.secret_key, str) else app.secret_key
        return hmac.new(key, json.dumps(payload, sort_keys=True).encode('utf-8'), hashlib.sha256).hexdigest()

    def token_matches(row, action):
        supplied = request.form.get('edit_token', '')
        return bool(re.fullmatch(r'[0-9a-f]{64}', supplied) and
                    hmac.compare_digest(supplied, edit_token(row, action)))

    def settings(errors=None, status=200):
        return render_template('settings.html', reference=references(), errors=errors or {},
                               reference_usage=usage_map()), status

    @app.route('/admin/settings', methods=['GET', 'POST'])
    @roles('admin')
    def settings_admin():
        errors = {}
        if request.method == 'POST':
            group = request.form.get('group', '')
            label = request.form.get('label', '').strip()
            if group not in GROUPS:
                errors['group'] = 'Choose a valid category.'
            elif group == 'employment_types':
                errors['group'] = FIXED_MESSAGE
            error = label_error(group, label)
            if error:
                errors['label'] = error
            if not errors:
                conn = get_db()
                try:
                    conn.execute('BEGIN IMMEDIATE')
                    error = label_error(group, label)
                    if error:
                        conn.rollback()
                        return settings({'label': error}, 400)
                    conn.execute('INSERT INTO reference_values(group_name,code,label) VALUES(?,?,?)',
                                 (group, 'custom_' + uuid.uuid4().hex[:12], label))
                    audit('reference_added', changes={'group': group, 'label': label})
                    conn.commit()
                    flash('Reference option added.', 'success')
                    return redirect(url_for('settings_admin'))
                except sqlite3.Error:
                    conn.rollback()
                    errors['_form'] = 'The option could not be added. Check for duplicates and try again.'
        return settings(errors, 400 if errors else 200)

    @app.route('/admin/settings/<int:reference_id>/edit', methods=['GET', 'POST'])
    @roles('admin')
    def reference_edit(reference_id):
        row = row_for(reference_id)
        if row['group_name'] == 'employment_types':
            abort(400, description=FIXED_MESSAGE)
        form = dict(label=row['label'], active=str(row['active']))
        errors, status = {}, 200
        token = edit_token(row, 'edit')
        if request.method == 'POST':
            form = dict(label=request.form.get('label', '').strip(), active=request.form.get('active', ''))
            conn = get_db()
            try:
                conn.execute('BEGIN IMMEDIATE')
                row = row_for(reference_id)
                if not token_matches(row, 'edit'):
                    conn.rollback()
                    errors['_form'] = 'This option changed or the form expired. Reload the latest option before saving.'
                    token, status = '', 409
                else:
                    error = label_error(row['group_name'], form['label'], reference_id)
                    if error:
                        errors['label'] = error
                    if form['active'] not in ('0', '1'):
                        errors['active'] = 'Choose Active or Inactive.'
                    if errors:
                        conn.rollback()
                        status = 400
                    else:
                        values = dict(label=form['label'], active=int(form['active']))
                        changes = {key: {'before': row[key], 'after': value} for key, value in values.items() if row[key] != value}
                        if changes:
                            conn.execute('UPDATE reference_values SET label=?,active=? WHERE id=?',
                                         (values['label'], values['active'], reference_id))
                            audit('reference_updated', changes={'reference_id': reference_id, 'group': row['group_name'], **changes})
                        conn.commit()
                        flash('Reference option updated.' if changes else 'No reference changes to save.', 'success')
                        return redirect(url_for('settings_admin'))
            except sqlite3.Error:
                conn.rollback()
                errors['_form'] = 'The option could not be saved. Reload the latest option and try again.'
                token, status = '', 409
            except Exception:
                conn.rollback()
                raise
        return render_template('reference_edit.html', reference_value=row, form=form, errors=errors,
                               edit_token=token, usage_count=usage(reference_id)), status

    @app.route('/admin/settings/<int:reference_id>/delete', methods=['GET', 'POST'])
    @roles('admin')
    def reference_delete(reference_id):
        row = row_for(reference_id)
        if row['group_name'] == 'employment_types':
            abort(400, description=FIXED_MESSAGE)
        errors, status = {}, 200
        token = edit_token(row, 'delete')
        count = usage(reference_id)
        if request.method == 'POST':
            conn = get_db()
            try:
                conn.execute('BEGIN IMMEDIATE')
                row = row_for(reference_id)
                count = usage(reference_id)
                if not token_matches(row, 'delete'):
                    errors['_form'] = 'This option changed or the form expired. Reload the latest option before deleting.'
                elif count:
                    errors['_form'] = f'This option is used by {count} staff profile(s). Deactivate it or reassign those profiles before deleting.'
                if errors:
                    conn.rollback()
                    token, status = '', 409
                else:
                    conn.execute('DELETE FROM reference_values WHERE id=?', (reference_id,))
                    audit('reference_deleted', changes={'reference_id': reference_id, 'group': row['group_name'],
                                                       'code': row['code'], 'label': row['label']})
                    conn.commit()
                    flash('Reference option deleted.', 'success')
                    return redirect(url_for('settings_admin'))
            except sqlite3.Error:
                conn.rollback()
                errors['_form'] = 'The option could not be deleted. Reload it and review its staff references.'
                token, status = '', 409
            except Exception:
                conn.rollback()
                raise
        return render_template('reference_delete.html', reference_value=row, errors=errors,
                               edit_token=token, usage_count=count), status
