"""Private, bounded Masterlist validation. No database or source-file persistence.

Only source metadata, approved column labels, counts, and generic validation
issues leave this module. Employee values and formulas never enter the report.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import stat
import unicodedata
import zipfile
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from defusedxml import ElementTree as SafeXML
from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter, range_boundaries

MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 20 * 1024 * 1024
MAX_ZIP_ENTRIES = 1000
MAX_COMPRESSION_RATIO = 200
MAX_ISSUES = 200
MAX_ROWS = 25000
MAX_COLUMNS = 128


class MasterlistError(ValueError):
    """A safe failure whose fixed message never contains source cell values."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# Canonical labels reflect the preview template, rather than arbitrary input.
# Targets are mapping proposals only. This parser never writes those fields.
_FIELDS = (
    ('staff_id', 'Staff ID', 'Staff', 'business', ('staff id', 'staff_id', 'employee id', 'staff code')),
    ('full_name', 'Name', 'Staff', 'business', ('name', 'full name', 'full_name', 'staff name')),
    ('position_id', 'Current > Position', 'Staff', 'business', ('current position', 'position', 'position_id')),
    ('job_level', 'Current > Level', 'Staff', 'restricted_personal', ('current level', 'level', 'staff level')),
    ('department_id', 'Current > Department', 'Staff', 'business', ('current department', 'department', 'department_id')),
    ('start_date', 'Joining Date', 'Staff', 'business', ('joining date', 'joiningdate', 'start_date', 'employment start date')),
    ('Contracts.contract_start_date', 'On-Going Contract > Start', 'Contracts', 'restricted_contract', ('on going contract start', 'ongoing contract start', 'contract start', 'contract start date', 'contract_start_date')),
    ('Contracts.contract_end_date', 'On-Going Contract > End', 'Contracts', 'restricted_contract', ('on going contract end', 'ongoing contract end', 'contract end', 'contract end date', 'contract_end_date')),
    ('date_of_birth', 'DOB', 'Staff', 'restricted_personal', ('dob', 'date of birth', 'birth date', 'date_of_birth')),
    ('personal_email', 'Contact > Personal Email', 'Staff', 'restricted_personal', ('contact personal email', 'personal email', 'personal_email')),
    ('work_email', 'Contact > Work Email', 'Staff', 'restricted_personal', ('contact work email', 'work email', 'business email', 'work_email')),
    ('phone', 'Contact > Phone Number', 'Staff', 'restricted_personal', ('contact phone number', 'phone number', 'phone', 'telephone')),
    ('whatsapp', 'Contact > Whatsapp', 'Staff', 'restricted_personal', ('contact whatsapp', 'whatsapp', 'whats app')),
    ('emergency_contact_name + emergency_contact_phone + emergency_contact_relationship', 'Contact > Emergency', 'Staff', 'restricted_personal', ('contact emergency', 'emergency', 'emergency contact', 'emergency_contact')),
    ('staff_documents.id_card', 'ID Card', 'HR review', 'restricted_review', ('id card', 'id card status')),
    ('staff_documents.family_card', 'Family Card', 'HR review', 'restricted_review', ('family card', 'family_card', 'family card status')),
    ('staff_documents.tax_id', 'Tax ID', 'HR review', 'restricted_review', ('tax id', 'tax_id', 'tax status')),
    ('gender', 'Gender', 'Staff', 'restricted_personal', ('gender',)),
    ('staff_documents.health_insurance', 'Insurance > Health', 'HR review', 'restricted_review', ('insurance health', 'health insurance', 'insurance_health')),
    ('staff_documents.employment_insurance', 'Insurance > Employment', 'HR review', 'restricted_review', ('insurance employment', 'employment insurance', 'insurance_employment')),
    ('staff_documents.personnel_detail', 'Personnel Detail Data', 'HR review', 'restricted_review', ('personnel detail data', 'personnel_detail_data')),
    ('staff_documents.code_of_conduct', 'Code of Conduct', 'HR review', 'restricted_review', ('code of conduct', 'code_of_conduct')),
    ('Contracts.signed_contract', 'Signed Contract', 'Contracts', 'restricted_review', ('signed contract', 'signed_contract')),
    ('previous_position', 'Prev. Position', 'Staff', 'restricted_personal', ('prev position', 'previous position', 'previous_position')),
    ('assignment_experience', 'Experience Assign.', 'Staff', 'restricted_personal', ('experience assign', 'experience assignment', 'experience_assignment')),
    ('current_address', 'Current Address', 'Staff', 'restricted_personal', ('current address', 'current_address', 'residential address')),
)


def _normalized(value) -> str:
    return unicodedata.normalize('NFKC', str(value)).strip().casefold()


def _header_key(value) -> str:
    return re.sub(r'[^\w]', '', _normalized(value)).replace('_', '')


_ALIASES = {}
_BY_TARGET = {}
for _target, _label, _owner, _classification, _aliases in _FIELDS:
    _spec = dict(label=_label, target=_target, ownership=_owner, classification=_classification)
    _BY_TARGET[_target] = _spec
    for _alias in (*_aliases, _label, _target):
        _ALIASES[_header_key(_alias)] = _spec

_REQUIRED = ('full_name', 'staff_id', 'position_id', 'department_id', 'start_date')
_DATES = {'start_date', 'date_of_birth', 'Contracts.contract_start_date', 'Contracts.contract_end_date'}
_EMAILS = {'personal_email', 'work_email'}
_DOCUMENTS = {target for target, _, _, classification, _ in _FIELDS if classification == 'restricted_review'}
_DOCUMENT_STATES = {'notrecorded', 'missing', 'requested', 'received', 'verified', 'notapplicable'}
_EMERGENCY_TARGET = 'emergency_contact_name + emergency_contact_phone + emergency_contact_relationship'
_EMAIL = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')
_XML_NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _formula(value, data_type=None) -> bool:
    if data_type == 'f':
        return True
    if not isinstance(value, str):
        return False
    candidate = value.lstrip()
    # International telephone prefixes remain plain text.
    return candidate.startswith('=') or bool(re.match(r'^[+\-@]\s*[A-Za-z_(]', candidate))


def _safe_name(value, default='masterlist.xlsx') -> str:
    name = re.split(r'[/\\]', str(value or default))[-1]
    return ''.join(ch for ch in name if ch.isprintable())[:160] or default


def _read_source(source, filename):
    supplied_name = filename
    if isinstance(source, (str, Path)):
        path = Path(source)
        supplied_name = filename or path.name
        try:
            with path.open('rb') as handle:
                raw = handle.read(MAX_SOURCE_BYTES + 1)
        except (OSError, ValueError):
            raise MasterlistError('SOURCE_UNREADABLE', 'The selected source could not be read.') from None
    elif hasattr(source, 'read'):
        position = None
        try:
            if hasattr(source, 'tell'):
                position = source.tell()
            if hasattr(source, 'seek'):
                source.seek(0)
            raw = source.read(MAX_SOURCE_BYTES + 1)
        except (OSError, ValueError, TypeError):
            raise MasterlistError('SOURCE_UNREADABLE', 'The selected source could not be read.') from None
        finally:
            if position is not None:
                try:
                    source.seek(position)
                except (OSError, ValueError):
                    pass
    else:
        raise MasterlistError('SOURCE_UNREADABLE', 'Select a local XLSX or UTF-8 CSV source.')
    if not isinstance(raw, bytes):
        raise MasterlistError('SOURCE_UNREADABLE', 'The source must be a binary XLSX or UTF-8 CSV file.')
    if len(raw) > MAX_SOURCE_BYTES:
        raise MasterlistError('SOURCE_TOO_LARGE', 'The source exceeds the 2 MiB size limit.')
    if not raw:
        raise MasterlistError('SOURCE_EMPTY', 'The source file is empty.')
    if supplied_name is None:
        supplied_name = 'masterlist.xlsx' if raw.startswith(b'PK\x03\x04') else 'masterlist.csv'
    name = _safe_name(supplied_name)
    extension = Path(name).suffix.casefold()
    if extension not in {'.xlsx', '.csv'}:
        raise MasterlistError('UNSUPPORTED_FORMAT', 'Only XLSX and UTF-8 CSV files are supported.')
    return raw, name, extension


def _safe_xml(raw):
    try:
        return SafeXML.fromstring(raw, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except Exception:
        # Parser diagnostics can contain source values, entity text or paths.
        raise MasterlistError('UNSAFE_XML', 'The workbook contains invalid or unsafe XML.') from None


def _check_archive(raw):
    """Validate the entire package before openpyxl can consume any XML."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError, ValueError):
        raise MasterlistError('INVALID_XLSX', 'The source is not a readable XLSX workbook.') from None
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise MasterlistError('ARCHIVE_LIMIT', 'The workbook contains too many package entries.')
        total = sum(item.file_size for item in entries)
        if total > MAX_UNCOMPRESSED_BYTES or total > len(raw) * MAX_COMPRESSION_RATIO:
            raise MasterlistError('ARCHIVE_LIMIT', 'The workbook exceeds the decompression safety limits.')
        seen = set()
        for item in entries:
            name = item.filename.replace('\\', '/')
            pieces = name.split('/')
            mode = (item.external_attr >> 16) & 0o170000
            if (name.startswith('/') or any(p == '..' for p in pieces) or
                    ':' in pieces[0] or '\x00' in name or mode == stat.S_IFLNK):
                raise MasterlistError('UNSAFE_ARCHIVE_PATH', 'The workbook contains an unsafe package path.')
            key = name.casefold()
            if key in seen:
                raise MasterlistError('INVALID_XLSX', 'The workbook contains duplicate package entries.')
            seen.add(key)
            if item.flag_bits & 1:
                raise MasterlistError('ENCRYPTED_WORKBOOK', 'Encrypted workbook packages are not supported.')
            if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise MasterlistError('UNSUPPORTED_COMPRESSION', 'Only standard stored or deflated XLSX package entries are supported.')
            if item.file_size and (not item.compress_size or item.file_size > item.compress_size * MAX_COMPRESSION_RATIO):
                raise MasterlistError('ARCHIVE_LIMIT', 'The workbook exceeds the decompression safety limits.')
            if ('vbaproject' in key or key.startswith(('xl/macrosheets/', 'xl/activex/', 'xl/externallinks/'))):
                raise MasterlistError('ACTIVE_CONTENT', 'Macros, active content and external workbook links are not supported.')
            if item.is_dir():
                continue
            try:
                content = archive.read(item)
            except Exception:
                raise MasterlistError('INVALID_XLSX', 'The workbook package could not be read safely.') from None
            probe = content[:128]
            for bom in (b'\xef\xbb\xbf', b'\xff\xfe', b'\xfe\xff'):
                if probe.startswith(bom):
                    probe = probe[len(bom):]
                    break
            probe = probe.lstrip(b' \t\r\n')
            if key.endswith(('.xml', '.rels')) or probe.startswith((b'<', b'\x00<')):
                tree = _safe_xml(content)
                if key == '[content_types].xml' and any('macroenabled' in str(v).casefold() for e in tree.iter() for v in e.attrib.values()):
                    raise MasterlistError('ACTIVE_CONTENT', 'Macro-enabled workbook content is not supported.')
                if key.endswith('.rels'):
                    for rel in tree:
                        target = rel.attrib.get('Target', '')
                        try:
                            external = bool(urlsplit(target).scheme) or target.startswith('//')
                        except ValueError:
                            raise MasterlistError('EXTERNAL_LINK', 'Invalid or external package links are not supported in preview uploads.') from None
                        if rel.attrib.get('TargetMode', '').casefold() == 'external' or external:
                            raise MasterlistError('EXTERNAL_LINK', 'External package links are not supported in preview uploads.')


class _Report:
    def __init__(self, source_name, sheet_name):
        self.value = dict(source_name=source_name, sheet_name=sheet_name, record_count=0,
                          field_count=0, columns=[], has_staff_id=False, missing_counts={},
                          issues=[], issue_count=0, warnings=[], preview_only=True, ready_for_import=False)
        self.targets = {}
        self.columns = []
        self.seen_ids = set()

    def issue(self, row, field, code, message):
        self.value['issue_count'] += 1
        if len(self.value['issues']) < MAX_ISSUES:
            self.value['issues'].append(dict(row=int(row), field=field, code=code, message=message))

    def headers(self, headers, row, formulas=()):
        for index, raw in enumerate(headers):
            if _blank(raw):
                continue
            column = get_column_letter(index + 1)
            spec = None if index in formulas else _ALIASES.get(_header_key(raw))
            entry = dict(column=column, **spec) if spec else dict(column=column,
                label=f'Unrecognized column {column}', target=None,
                ownership='Unassigned', classification='unmapped')
            self.value['columns'].append(entry)
            self.columns.append((index, entry))
            target = entry['target']
            self.value['missing_counts'].setdefault(entry['label'], 0)
            if index in formulas:
                self.issue(row, entry['label'], 'FORMULA_NOT_SUPPORTED', 'Formulas are not supported in source headers.')
            elif not spec:
                self.issue(row, entry['label'], 'UNMAPPED_COLUMN', 'This column has no approved mapping and requires review.')
            elif target in self.targets:
                self.issue(row, entry['label'], 'DUPLICATE_FIELD_COLUMN', 'More than one source column maps to this field.')
            else:
                self.targets[target] = index
        self.value['field_count'] = len(self.columns)
        self.value['has_staff_id'] = 'staff_id' in self.targets
        for target in _REQUIRED:
            label = _BY_TARGET[target]['label']
            self.value['missing_counts'].setdefault(label, 0)
            if target not in self.targets:
                self.issue(row, label, 'MISSING_REQUIRED_COLUMN', 'A required identity or employment column is missing.')
        if not self.value['has_staff_id']:
            self.value['warnings'].append('No Staff ID column is available. Obtain an approved identity mapping before any future import. Never match automatically by name or identity-document number.')
        if any(entry['ownership'] == 'Contracts' for _, entry in self.columns):
            self.value['warnings'].append('Contract columns are maintained in the contract workspace. This preview does not persist or synchronize contract facts.')
        if any(entry['classification'] == 'restricted_review' for _, entry in self.columns):
            self.value['warnings'].append('Document, insurance and signature headings require HR clarification. They do not authorize collecting raw identity numbers or scanned documents.')
        if _EMERGENCY_TARGET in self.targets:
            self.value['warnings'].append('The Emergency column requires a confirmed split into contact name, phone and relationship. No automatic split or employee match is performed.')
        if not self.columns:
            raise MasterlistError('MISSING_HEADERS', 'No source column headers were found.')

    def record(self, row, values, formula_columns=()):
        if all(_blank(value) for value in values):
            return
        self.value['record_count'] += 1
        formula_columns = set(formula_columns)
        for index, value in enumerate(values):
            if _formula(value):
                formula_columns.add(index)
        by_index = {index: entry for index, entry in self.columns}
        for index in sorted(formula_columns):
            label = by_index.get(index, {}).get('label', f'Unmapped column {get_column_letter(index + 1)}')
            self.issue(row, label, 'FORMULA_NOT_SUPPORTED', 'Formulas are not supported and were not evaluated.')

        for index, entry in self.columns:
            value = values[index] if index < len(values) else None
            if _blank(value):
                self.value['missing_counts'][entry['label']] += 1
        for target in _REQUIRED:
            index = self.targets.get(target)
            value = values[index] if index is not None and index < len(values) else None
            if _blank(value):
                label = _BY_TARGET[target]['label']
                if index is None:
                    self.value['missing_counts'][label] += 1
                self.issue(row, label, 'MISSING_REQUIRED_VALUE', 'A required identity or employment value is missing.')

        parsed_dates = {}
        for target, index in self.targets.items():
            value = values[index] if index < len(values) else None
            if _blank(value) or index in formula_columns:
                continue
            label = _BY_TARGET[target]['label']
            if target in _DATES:
                parsed = _date_value(value)
                if parsed is None:
                    self.issue(row, label, 'INVALID_DATE', 'Use a real date or an ISO date in YYYY-MM-DD format.')
                else:
                    parsed_dates[target] = parsed
            elif target in _EMAILS:
                if not isinstance(value, str) or len(value.strip()) > 254 or not _EMAIL.fullmatch(value.strip()):
                    self.issue(row, label, 'INVALID_EMAIL', 'The supplied email value requires correction.')
            elif target == 'staff_id':
                text = str(value).strip()
                if not 1 <= len(text) <= 50 or not text.isprintable():
                    self.issue(row, label, 'INVALID_STAFF_ID', 'Use a printable Staff ID of 1 to 50 characters.')
                key = hashlib.sha256(_normalized(value).encode('utf-8')).digest()
                if key in self.seen_ids:
                    self.issue(row, label, 'DUPLICATE_STAFF_ID', 'A duplicate normalized Staff ID occurs in this source.')
                self.seen_ids.add(key)
                if isinstance(value, (int, float)):
                    self.issue(row, label, 'IDENTIFIER_AS_NUMBER', 'Store Staff IDs as text to preserve formatting and leading zeroes.')
            elif target in _DOCUMENTS and _header_key(value) not in _DOCUMENT_STATES:
                self.issue(row, label, 'REVIEW_DOCUMENT_VALUE', 'The document, insurance or signature value needs HR review. No raw value is included in this report.')
            elif target == _EMERGENCY_TARGET:
                self.issue(row, label, 'REVIEW_EMERGENCY_STRUCTURE', 'Confirm separate emergency-contact name, phone and relationship before mapping this source column.')
        start, end = parsed_dates.get('Contracts.contract_start_date'), parsed_dates.get('Contracts.contract_end_date')
        if start and end and end < start:
            self.issue(row, _BY_TARGET['Contracts.contract_end_date']['label'], 'CONTRACT_DATE_ORDER', 'Contract date order requires review by the contract owner.')

    def finish(self):
        if self.value['issue_count'] > MAX_ISSUES:
            self.value['warnings'].append('Only the first 200 issue details are displayed. The total issue count includes every detected issue.')
        if self.value['record_count'] == 0:
            self.value['warnings'].append('This source is an empty template. Blank formatted rows are not employee records or missing employee values.')
        self.value['warnings'].append('Preview only. No employee values are returned, no database writes occur, and this result never authorizes an import.')
        return self.value


def _date_value(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value.strip()):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    return None


def _merged_headers(raw, worksheet_path, first, second):
    # Read-only worksheets do not expose merge ranges. Inspect only merge refs
    # in the already validated worksheet XML, without saving the workbook.
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        part = worksheet_path.lstrip('/')
        tree = _safe_xml(archive.read(part))
    for merge in tree.findall('m:mergeCells/m:mergeCell', _XML_NS):
        try:
            low_col, low_row, high_col, high_row = range_boundaries(merge.attrib.get('ref', ''))
        except (ValueError, TypeError):
            raise MasterlistError('INVALID_XLSX', 'The workbook contains an invalid header merge.') from None
        if low_row > 3 or high_row < 2:
            continue
        if low_col < 1 or high_col > MAX_COLUMNS:
            raise MasterlistError('WORKSHEET_LIMIT', 'The worksheet exceeds the supported row or column limit.')
        if low_row not in (2, 3):
            continue
        source = first if low_row == 2 else second
        value = source[low_col - 1]
        for row in range(max(low_row, 2), min(high_row, 3) + 1):
            target = first if row == 2 else second
            for col in range(low_col - 1, high_col):
                target[col] = value
    return first, second


def _xlsx(raw, name):
    _check_archive(raw)
    workbook = None
    try:
        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        visible = [sheet for sheet in workbook.worksheets if sheet.sheet_state == 'visible']
        if not visible:
            raise MasterlistError('MISSING_SHEET', 'No visible worksheet is available for preview.')
        worksheet = next((sheet for sheet in visible if sheet.title == 'Sheet2'), visible[0])
        if (worksheet.max_row or 0) > MAX_ROWS or (worksheet.max_column or 0) > MAX_COLUMNS:
            raise MasterlistError('WORKSHEET_LIMIT', 'The worksheet exceeds the supported row or column limit.')
        report = _Report(name, worksheet.title)
        if worksheet.title != 'Sheet2':
            report.value['warnings'].append('The expected Sheet2 worksheet was unavailable. The first visible worksheet was inspected.')
        if len(workbook.worksheets) > 1:
            report.value['warnings'].append('Only the selected visible worksheet was inspected. Other worksheets were not treated as employee records.')
        width = max(worksheet.max_column or 1, 25)
        top = list(worksheet.iter_rows(min_row=1, max_row=3, max_col=width))
        while len(top) < 3:
            top.append(())
        rows = [[cell.value for cell in cells] + [None] * (width - len(cells)) for cells in top]
        first, second = _merged_headers(raw, worksheet._worksheet_path, list(rows[1]), list(rows[2]))
        combined = [f'{a} > {b}' if not _blank(a) and not _blank(b) and a != b else (b if not _blank(b) else a) for a, b in zip(first, second)]
        score = sum(_header_key(value) in _ALIASES for value in combined if not _blank(value))
        first_score = sum(_header_key(value) in _ALIASES for value in rows[0] if not _blank(value))
        if score >= 2 and first_score < 2:
            headers, header_row, data_start = combined, 3, 4
            formulas = {index for index in range(width) if any(index < len(cells) and cells[index].data_type == 'f' for cells in top[1:3])}
        else:
            headers, header_row, data_start = rows[0], 1, 2
            formulas = {index for index, cell in enumerate(top[0]) if cell.data_type == 'f'}
        report.headers(headers, header_row, formulas)
        for row_number, cells in enumerate(worksheet.iter_rows(min_row=data_start, max_col=width), data_start):
            values = [cell.value for cell in cells]
            formula_columns = {index for index, cell in enumerate(cells) if cell.data_type == 'f'}
            report.record(row_number, values, formula_columns)
        return report.finish()
    except MasterlistError:
        raise
    except Exception:
        raise MasterlistError('INVALID_XLSX', 'The workbook could not be inspected safely. Check its format and structure.') from None
    finally:
        if workbook is not None:
            workbook.close()


def _csv(raw, name):
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeError:
        raise MasterlistError('CSV_ENCODING', 'Use a standard UTF-8 CSV file.') from None
    if '\x00' in text:
        raise MasterlistError('INVALID_CSV', 'The CSV contains unsupported control data.')
    report = _Report(name, 'CSV')
    try:
        reader = csv.reader(io.StringIO(text, newline=''), strict=True)
        headers = next(reader, None)
        if not headers:
            raise MasterlistError('MISSING_HEADERS', 'No source column headers were found.')
        if len(headers) > MAX_COLUMNS:
            raise MasterlistError('WORKSHEET_LIMIT', 'The source exceeds the supported row or column limit.')
        report.headers(headers, 1, {index for index, value in enumerate(headers) if _formula(value)})
        for row_number, row in enumerate(reader, 2):
            if row_number > MAX_ROWS or len(row) > MAX_COLUMNS:
                raise MasterlistError('WORKSHEET_LIMIT', 'The source exceeds the supported row or column limit.')
            if len(row) > len(headers) and any(not _blank(v) for v in row[len(headers):]):
                report.issue(row_number, 'Row structure', 'EXTRA_COLUMNS', 'This row contains values outside the declared source columns.')
            report.record(row_number, row)
    except MasterlistError:
        raise
    except (csv.Error, UnicodeError, ValueError):
        raise MasterlistError('INVALID_CSV', 'The CSV could not be inspected. Check its standard UTF-8 CSV structure.') from None
    return report.finish()


def parse_masterlist(source, filename=None):
    """Return JSON-safe metadata/counts/issues. Never return employee cell data.

    ``source`` is a local Path or binary stream. Upload callers should pass the
    original filename for extension validation. Errors are safe MasterlistError
    instances. No database, network or filesystem-write function is invoked.
    """
    raw, name, extension = _read_source(source, filename)
    return _xlsx(raw, name) if extension == '.xlsx' else _csv(raw, name)
