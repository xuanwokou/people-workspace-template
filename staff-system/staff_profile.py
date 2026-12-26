"""Optional, restricted profile information for the staff directory.

Identity/insurance numbers are deliberately not inferred from ambiguous headings.
This module never contacts document hosts or sends employee information elsewhere.
"""
import re
from datetime import date
from urllib.parse import urlsplit

PROFILE_FIELDS = (
 'job_level','personal_email','work_email','whatsapp',
 'emergency_contact_name','emergency_contact_phone','emergency_contact_relationship',
 'date_of_birth','gender','current_address','previous_position','assignment_experience',
 'highest_education','field_of_study','skills','certifications','languages','specialization',
)
PROFILE_LABELS = {
 'job_level':'Job level', 'personal_email':'Personal email', 'work_email':'Work email',
 'whatsapp':'WhatsApp number', 'emergency_contact_name':'Emergency contact name',
 'emergency_contact_phone':'Emergency contact phone',
 'emergency_contact_relationship':'Emergency contact relationship',
 'date_of_birth':'Date of birth', 'gender':'Gender', 'current_address':'Current residential address',
 'previous_position':'Previous position', 'assignment_experience':'Assignment experience',
 'highest_education':'Highest education', 'field_of_study':'Field of study',
 'skills':'Skills', 'certifications':'Certifications', 'languages':'Languages',
 'specialization':'Areas of specialization',
}
MULTILINE_FIELDS = {'current_address','assignment_experience','skills','certifications','specialization'}
PROFILE_SECTIONS = (
 ('Role and additional contact information',('job_level','work_email','personal_email','whatsapp')),
 ('Emergency contact',('emergency_contact_name','emergency_contact_phone','emergency_contact_relationship')),
 ('Restricted personal details',('date_of_birth','gender','current_address')),
 ('Previous work and assignments',('previous_position','assignment_experience')),
 ('Education and capabilities',('highest_education','field_of_study','skills','certifications','languages','specialization')),
)
PROFILE_CHOICES = {
 'job_level':('Executive','Manager','Supervisor','Senior Officer','Officer'),
 'gender':('Male','Female'),
}
DOCUMENT_KINDS = (
 ('id_card','ID Card'), ('family_card','Family Card'), ('tax_id','Tax ID'),
 ('health_insurance','Health insurance'), ('employment_insurance','Employment insurance'),
 ('personnel_detail','Personnel detail data'), ('code_of_conduct','Code of Conduct'),
)
DOCUMENT_STATUSES = (
 ('not_recorded','Not recorded'), ('missing','Missing'), ('requested','Requested'),
 ('received','Received'), ('verified','Verified'), ('not_applicable','Not applicable'),
)

def load_profile(conn, staff_pk):
    row=conn.execute('SELECT * FROM staff_details WHERE staff_id=?',(staff_pk,)).fetchone()
    return {key:(row[key] if row else '') for key in PROFILE_FIELDS}

def load_documents(conn, staff_pk):
    saved={r['kind']:dict(r) for r in conn.execute('SELECT * FROM staff_documents WHERE staff_id=?',(staff_pk,))}
    return [dict(kind=kind,label=label,**{k:v for k,v in saved.get(kind,{}).items() if k not in ('kind','staff_id')})
            if kind in saved else dict(kind=kind,label=label,status='not_recorded',document_url='')
            for kind,label in DOCUMENT_KINDS]

def validate_profile(form, current=None, documents=(), document_hosts=()):
    current=current or {}
    profile={key:str(form.get(key,current.get(key,'')) or '').strip() for key in PROFILE_FIELDS}
    errors={}
    limits={'personal_email':254,'work_email':254,'whatsapp':40,'emergency_contact_phone':40,
            'emergency_contact_name':150,'emergency_contact_relationship':100,'date_of_birth':10,
            'gender':80,'current_address':2000,'assignment_experience':3000,'skills':2000,
            'certifications':2000,'specialization':2000}
    for key,value in profile.items():
        limit=limits.get(key,200)
        safe=value.replace('\r','').replace('\n','') if key in MULTILINE_FIELDS else value
        if len(value)>limit or (safe and not safe.isprintable()):
            errors[key]=f'Use valid text of up to {limit} characters.'
    for key in ('personal_email','work_email'):
        if profile[key] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',profile[key]):
            errors[key]='Enter a valid email address.'
    for key in ('whatsapp','emergency_contact_phone'):
        if profile[key] and not any(c.isdigit() for c in profile[key]):
            errors[key]='Enter a phone number, including any required country or area code.'
    dob=profile['date_of_birth']
    if dob:
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',dob): raise ValueError
            birth=date.fromisoformat(dob)
            if birth>date.today(): errors['date_of_birth']='Date of birth cannot be in the future.'
            joining=form.get('start_date',current.get('start_date',''))
            if re.fullmatch(r'\d{4}-\d{2}-\d{2}',joining or '') and birth>date.fromisoformat(joining):
                errors['date_of_birth']='Date of birth cannot be after the employment start date.'
        except ValueError: errors['date_of_birth']='Enter a valid date in YYYY-MM-DD format.'
    old={item['kind']:item for item in documents}
    result=[]
    allowed={s[0] for s in DOCUMENT_STATUSES}
    hosts={str(host).strip().lower().rstrip('.') for host in document_hosts if str(host).strip()}
    for kind,label in DOCUMENT_KINDS:
        prior=old.get(kind,{})
        status=str(form.get(f'doc_{kind}_status',prior.get('status','not_recorded'))).strip()
        url=str(form.get(f'doc_{kind}_url',prior.get('document_url',''))).strip()
        if status not in allowed:
            errors[f'doc_{kind}_status']='Choose a valid document status.'
        if url:
            try:
                parts=urlsplit(url)
                valid=(len(url)<=2000 and url.isprintable() and parts.scheme=='https' and
                       parts.hostname in hosts and parts.username is None and parts.password is None and
                       parts.port in (None,443) and '\\' not in url)
            except ValueError: valid=False
            if not valid:
                errors[f'doc_{kind}_url']='Use an HTTPS document link on an approved storage host.'
            if status in ('not_recorded','missing','not_applicable'):
                errors[f'doc_{kind}_status']='Choose an appropriate recorded status or remove the document link.'
        result.append(dict(kind=kind,label=label,status=status,document_url=url))
    return profile,result,errors

def save_profile(conn,staff_pk,profile,documents,actor_id,stamp):
    fields=('staff_id',*PROFILE_FIELDS)
    conn.execute('INSERT INTO staff_details('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+') '
                 'ON CONFLICT(staff_id) DO UPDATE SET '+','.join(k+'=excluded.'+k for k in PROFILE_FIELDS),
                 [staff_pk,*[profile[k] for k in PROFILE_FIELDS]])
    for item in documents:
        old=conn.execute('SELECT status,document_url FROM staff_documents WHERE staff_id=? AND kind=?',
                         (staff_pk,item['kind'])).fetchone()
        if old and old['status']==item['status'] and old['document_url']==item['document_url']: continue
        if not old and item['status']=='not_recorded' and not item['document_url']: continue
        conn.execute('''INSERT INTO staff_documents(staff_id,kind,status,document_url,updated_at,updated_by)
                        VALUES(?,?,?,?,?,?) ON CONFLICT(staff_id,kind) DO UPDATE SET
                        status=excluded.status,document_url=excluded.document_url,
                        updated_at=excluded.updated_at,updated_by=excluded.updated_by''',
                     (staff_pk,item['kind'],item['status'],item['document_url'],stamp,actor_id))

def completeness(record,profile,documents):
    """Presence only, never return field values or treat optional data as mandatory."""
    docs={d['kind']:d for d in documents}
    result=[]
    def add(column,label,present,category='Optional profile',owner='Staff'):
        result.append(dict(column=column,label=label,state='provided' if present else 'not_recorded',category=category,owner=owner))
    for col,label,key in [('A','Name','full_name'),('B','Current position','position'),('D','Department','department'),
                          ('E','Joining date','start_date'),('K','Phone number','phone')]:
        add(col,label,bool(record.get(key)),'Core and contact')
    for col,label,key in [('C','Job level','job_level'),('H','Date of birth','date_of_birth'),
        ('I','Personal email','personal_email'),('J','Work email','work_email'),('L','WhatsApp','whatsapp'),
        ('Q','Gender','gender'),('W','Previous position','previous_position'),
        ('X','Assignment experience','assignment_experience'),('Y','Current residential address','current_address')]:
        add(col,label,bool(profile.get(key)))
    emergency=bool(profile.get('emergency_contact_name') and profile.get('emergency_contact_phone'))
    add('M','Emergency contact name and phone',emergency)
    if not emergency and (profile.get('emergency_contact_name') or profile.get('emergency_contact_phone')):
        result[-1]['state']='partial'
    for col,kind in [('N','id_card'),('O','family_card'),('P','tax_id'),('R','health_insurance'),
                     ('S','employment_insurance'),('T','personnel_detail'),('U','code_of_conduct')]:
        label=dict(DOCUMENT_KINDS)[kind]
        status=docs[kind]['status']
        add(col,label,status in ('received','verified','not_applicable'),'Restricted document metadata')
        result[-1]['state']=status
    for col,label in [('F','Current contract start'),('G','Current contract end'),('V','Signed contract')]:
        result.append(dict(column=col,label=label,state='delegated',category='Personnel and contract module',owner='Contracts'))
    result.sort(key=lambda item:item['column'])
    core=('staff_id','full_name','department_id','position_id','status_id','start_date')
    return dict(items=result,source_field_count=25,
        core_required_total=len(core),core_required_present=sum(bool(record.get(k)) for k in core),
        source_owned_count=22,delegated_count=3,
        source_recorded_count=sum(item['owner']=='Staff' and item['state'] in ('provided','received','verified','not_applicable') for item in result))
