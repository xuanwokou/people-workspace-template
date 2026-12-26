"""Staff business rules and SQLite operations shared by forms and file imports.

Callers own the transaction so a profile, its document states and its audit
event can be saved together. These objects never need a Flask request.
"""
from datetime import date
import math
import re
import sqlite3

from db import normalized
from staff_profile import load_profile


class StaffConflict(Exception):
    """The staff version being edited no longer matches the stored record."""


class StaffPolicy:
    """Define editable fields, mandatory inputs and the external projection."""

    fields = ('staff_id', 'full_name', 'email', 'phone', 'department_id', 'position_id',
              'location_id', 'employment_type_id', 'status_id', 'start_date', 'supervisor_id')
    lookups = {'department_id': 'departments', 'position_id': 'positions',
               'location_id': 'locations', 'employment_type_id': 'employment_types',
               'status_id': 'statuses'}
    required = ('staff_id', 'full_name', 'department_id', 'position_id', 'status_id', 'start_date')
    employment_types = frozenset(('full_time', 'part_time', 'intern'))
    public_fields = ('id', 'staff_id', 'full_name', 'department_id', 'department',
                     'position_id', 'position', 'location_id', 'location', 'employment_type_id',
                     'employment_type', 'status_id', 'status', 'status_code', 'start_date',
                     'supervisor_id', 'supervisor_name', 'updated_at', 'version')

    @classmethod
    def public(cls, record):
        return {field: record[field] for field in cls.public_fields}

    @classmethod
    def parse(cls, form, current=None):
        data = {key: form.get(key, '').strip() for key in cls.fields}
        if (current and current.get('employment_type_id') and
                current.get('employment_type_code') not in cls.employment_types and
                not data['employment_type_id'] and form.get('employment_type_unchanged') == '1'):
            data['employment_type_id'] = str(current['employment_type_id'])
        errors = {key: 'This field is required.' for key in cls.required if not data[key]}
        for key, limit in [('staff_id', 50), ('full_name', 150), ('email', 254), ('phone', 40)]:
            value = data[key]
            if len(value) > limit or (value and not value.isprintable()):
                errors[key] = f'Use printable text of up to {limit} characters.'
        if data['email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', data['email']):
            errors['email'] = 'Enter a valid email address.'
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', data['start_date']):
                raise ValueError
            date.fromisoformat(data['start_date'])
        except ValueError:
            errors.setdefault('start_date', 'Enter a valid date in YYYY-MM-DD format.')
        if current and data['supervisor_id'] == current['id']:
            errors['supervisor_id'] = 'An employee cannot supervise themselves.'
        return data, errors


class StaffRepository:
    """Use the same field rules for SQL, manual edits, CSV/XLSX and the read API."""

    SELECT = '''SELECT s.*,d.label AS department,p.label AS position,
        l.label AS location,e.label AS employment_type,e.code AS employment_type_code,
        e.active AS employment_type_active,st.label AS status,st.code AS status_code,
        sup.full_name AS supervisor_name,u.display_name AS updated_by_name,
        creator.display_name AS created_by_name
        FROM staff s
        JOIN reference_values d ON d.id=s.department_id
        JOIN reference_values p ON p.id=s.position_id
        JOIN reference_values st ON st.id=s.status_id
        LEFT JOIN reference_values l ON l.id=s.location_id
        LEFT JOIN reference_values e ON e.id=s.employment_type_id
        LEFT JOIN staff sup ON sup.id=s.supervisor_id
        LEFT JOIN users u ON u.id=s.updated_by
        LEFT JOIN users creator ON creator.id=s.created_by'''

    def __init__(self, connection: sqlite3.Connection, policy=StaffPolicy):
        self.conn = connection
        self.policy = policy

    def validate(self, form, current=None):
        data, errors = self.policy.parse(form, current)
        for key, group in self.policy.lookups.items():
            if not data[key]:
                data[key] = None
                continue
            option = self.conn.execute(
                'SELECT id,active,code FROM reference_values WHERE id=? AND group_name=?',
                (data[key], group)).fetchone()
            unchanged = option and current and current[key] == option['id']
            if not option or (not option['active'] and not unchanged):
                errors[key] = 'Select a valid option.'
            elif (key == 'employment_type_id' and not unchanged
                  and option['code'] not in self.policy.employment_types):
                errors[key] = 'Choose Full-time, Part-time or Internship.'
            else:
                data[key] = option['id']
        supervisor = data['supervisor_id'] or None
        data['supervisor_id'] = supervisor
        if supervisor and not self.conn.execute('SELECT 1 FROM staff WHERE id=?', (supervisor,)).fetchone():
            errors['supervisor_id'] = 'Select a valid supervisor.'
        return data, errors

    def get(self, staff_pk, *, public=False):
        row = self.conn.execute(self.SELECT + ' WHERE s.id=?', (staff_pk,)).fetchone()
        if not row:
            return None
        if public:
            return self.policy.public(row)
        return {**row, **load_profile(self.conn, staff_pk)}

    @staticmethod
    def _where(filters):
        clauses, values = [], []
        query = normalized(filters.get('q', ''))[:150]
        if query:
            literal = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
            clauses.append("(s.full_name_key LIKE ? ESCAPE '\\' OR s.staff_id_key LIKE ? ESCAPE '\\')")
            values.extend([literal, literal])
        for param in ('department', 'position', 'status', 'location'):
            value = filters.get(param, '')
            if value:
                clauses.append(f's.{param}_id=?')
                values.append(value)
        return (' WHERE ' + ' AND '.join(clauses)) if clauses else '', values

    def page(self, filters, page=1, per_page=25, *, public=False):
        clause, values = self._where(filters)
        total = self.conn.execute('SELECT count(*) FROM staff s' + clause, values).fetchone()[0]
        pages = max(1, math.ceil(total / per_page))
        page = min(max(1, page), pages)
        rows = self.conn.execute(self.SELECT + clause +
            ' ORDER BY s.full_name_key,s.id LIMIT ? OFFSET ?', [*values, per_page, (page - 1) * per_page])
        project = self.policy.public if public else dict
        return [project(row) for row in rows], total, page, pages

    def recent(self, limit=5):
        rows = self.conn.execute(self.SELECT + ' ORDER BY s.updated_at DESC,s.full_name_key LIMIT ?', (limit,))
        return [self.policy.public(row) for row in rows]

    def export_rows(self, filters):
        clause, values = self._where(filters)
        return self.conn.execute(self.SELECT + clause + ' ORDER BY s.full_name_key,s.id', values).fetchall()

    def _values(self, data):
        return [*[data[key] for key in self.policy.fields],
                normalized(data['staff_id']), normalized(data['full_name'])]

    def insert(self, staff_pk, data, stamp, actor_id):
        fields = ('id', *self.policy.fields, 'staff_id_key', 'full_name_key',
                  'created_at', 'updated_at', 'created_by', 'updated_by')
        values = [staff_pk, *self._values(data), stamp, stamp, actor_id, actor_id]
        slots = ','.join('?' for _ in fields)
        self.conn.execute(f"INSERT INTO staff ({','.join(fields)}) VALUES ({slots})", values)

    def update(self, staff_pk, data, stamp, actor_id, version):
        fields = (*self.policy.fields, 'staff_id_key', 'full_name_key', 'updated_at', 'updated_by')
        assignments = ','.join(key + '=?' for key in fields)
        cursor = self.conn.execute(
            f'UPDATE staff SET {assignments},version=version+1 WHERE id=? AND version=?',
            [*self._values(data), stamp, actor_id, staff_pk, version])
        if cursor.rowcount != 1:
            raise StaffConflict()
