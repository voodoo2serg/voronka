"""Canonical received calculations, append-only by diagnostic identity, not a site proxy."""
import hashlib,json,math,statistics
from fastapi import HTTPException
from sqlalchemy import select
from app.crm_models import IntegrationInbox
from app.crm_service import uid

SOURCE='crm_diagnostic_archive'

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def require(condition):
    if not condition:raise ValueError('Incomplete calculation')


def validate_calculation(report):
    fact=report.get('factAssessment')
    if fact is None:return False # Old reports remain explicitly incomplete for FACT aggregation.
    try:
        if isinstance(fact,dict) and 'calculation' not in fact and fact.get('scoringStatus')=='self_assessed' and 'calculatedScores' in fact and fact['calculatedScores'] is None:
            require(isinstance(fact.get('schemaVersion'),str) and fact['schemaVersion'])
            require(isinstance(fact.get('questionnaire'),dict) and fact['questionnaire'])
            scores=fact['confirmedScores'];require(isinstance(scores,list) and len(scores)==5)
            require(all(type(v) in (int,float) and math.isfinite(v) and 0<=v<=10 for v in scores))
            require(isinstance(report['submission']['fact']['answers'],dict))
            digest(report)
            return False
        calculation=fact['calculation'];rules=calculation['methodology'];questionnaire=calculation['questionnaire'];result=calculation['result']
        require(isinstance(questionnaire,dict) and questionnaire)
        maximum=rules['scaleMaximum'];require(type(maximum) in (int,float) and math.isfinite(maximum) and maximum>0)
        require(len(rules['components'])==15 and len(rules['axes'])==5)
        require(isinstance(report['submission']['fact']['answers'],dict))
        for version in ('questionnaireVersion','methodologyVersion','aggregationVersion'):
            require(isinstance(result[version],str) and result[version] and result[version]==rules[version])
        statuses={'observed','missing','unknown','declined','not_applicable','partial','insufficient'}
        for group,ids in [('indicators',list(rules['indicators'])),('components',[v['id'] for v in rules['components']]),('axes',[v['id'] for v in rules['axes']])]:
            require(len(set(ids))==len(ids) and set(result[group])==set(ids))
            for estimate in result[group].values():
                require(estimate['status'] in statuses)
                lo,hi,coverage=estimate['lower'],estimate['upper'],estimate['coverage']
                require(all(type(v) in (int,float) and math.isfinite(v) for v in (lo,hi,coverage)))
                require(0<=lo<=hi<=maximum and 0<=coverage<=1)
                value=estimate['value']
                require(value is None or type(value) in (int,float) and math.isfinite(value) and lo<=value<=hi)
        require(isinstance(result['appliedCaps'],list) and isinstance(rules['caps'],list))
        for cap in result['appliedCaps']:
            require(cap['axis'] in result['axes'] and type(cap['certain']) is bool)
            require(type(cap['maximum']) in (int,float) and 0<=cap['maximum']<=maximum and isinstance(cap['reason'],str))
        digest(report)
    except (KeyError,TypeError,ValueError,AssertionError,AttributeError,OverflowError):
        raise HTTPException(422,'Неполный расчёт диагностики: нужны версии, 15 компонентов, 5 осей, показатели, границы и ограничения') from None
    return True

def store(db,body,person_id):
    if body.report is None:return
    complete=validate_calculation(body.report)
    content_hash=digest(body.report)
    row=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source==SOURCE,IntegrationInbox.event_key==body.diagnostic_id))
    if row:
        if row.payload['sha256']!=content_hash:raise HTTPException(409,'Архив диагностики неизменяем; результат с этим номером уже сохранён')
        return
    db.add(IntegrationInbox(id=uid(),source=SOURCE,event_key=body.diagnostic_id,kind='diagnostic.record',state='archived',payload={
        'schema':'crm-diagnostic-record/1','sha256':content_hash,'project_id':body.project_id,'person_id':person_id,
        'diagnostic_id':body.diagnostic_id,'completed_at':body.completed_at,'cohort':body.cohort,
        'fact_complete':complete,'report':body.report}))

def records(db,project_id,filters,include_incomplete=False):
    found=[]
    # Bound memory and never return partially scanned aggregates as complete.
    rows=db.scalars(select(IntegrationInbox).where(IntegrationInbox.source==SOURCE,IntegrationInbox.payload['project_id'].as_string()==project_id).order_by(IntegrationInbox.created_at).limit(10001)).all()
    if len(rows)>10000:raise HTTPException(422,'Архив превышает предел выборки; требуется постраничный расчёт')
    from app.privacy_guard import assert_allowed
    for row in rows:
        p=row.payload
        if p['project_id']!=project_id or not p['fact_complete'] and not include_incomplete:continue
        report=p['report']
        if digest(report)!=p['sha256']:raise HTTPException(503,'Целостность архива диагностики нарушена')
        if any(filters.get(k) and p.get(field,'')!=filters[k] for k,field in [('cohort','cohort')]):continue
        if filters.get('from') and p['completed_at']<filters['from']:continue
        if filters.get('to') and p['completed_at']>filters['to']:continue
        if filters.get('study') and (report.get('study') or {}).get('code')!=filters['study']:continue
        deleted=db.scalar(select(IntegrationInbox.id).where(IntegrationInbox.source=='solo_pr_prisma',IntegrationInbox.event_key=='prisma5-delete:'+p['diagnostic_id']))
        if deleted:continue
        try:assert_allowed(db,email=report['submission']['contact']['email'])
        except HTTPException as exc:
            if exc.status_code==410:continue
            raise
        fact=report.get('factAssessment') or {}
        if not fact:continue
        result=(fact.get('calculation') or {}).get('result',{})
        if filters.get('methodology') and result.get('methodologyVersion')!=filters['methodology']:continue
        answers=(report['submission'].get('fact') or {}).get('answers',{})
        matched=True
        for key,field in [('specialization','current_specialization'),('employment','employment_models'),('experience','experienced_meaning_territories'),('interest','desired_meaning_territories')]:
            value=answers.get(field);wanted=filters.get(key)
            if wanted and (wanted not in value if isinstance(value,list) else value!=wanted):matched=False
        if matched:found.append(p)
    return found


def structured_export(db,project_id,filters,view):
    """Owner-authorized pseudonymous rows: no minimum cohort restriction on this export."""
    import csv,io,uuid
    out=io.StringIO();writer=csv.writer(out)
    warning='Сочетания ответов могут позволить узнать участника; анонимность не гарантируется'
    writer.writerow(['export_id','kind','key','value','lower','upper','coverage','status','questionnaire_version','methodology_version','aggregation_version','Предупреждение'])
    for p in records(db,project_id,filters,include_incomplete=True):
        report=p['report'];fact=report['factAssessment'];calc=fact.get('calculation') or {};result=calc.get('result') or {}
        questionnaire=calc.get('questionnaire') or fact.get('questionnaire') or {}
        ident=str(uuid.uuid4())
        versions=[result.get('questionnaireVersion',fact.get('schemaVersion','')),result.get('methodologyVersion',''),result.get('aggregationVersion','')]
        def emit(kind,key,value,estimate=None):
            estimate=estimate or {}
            values=[ident,kind,key,value,estimate.get('lower',''),estimate.get('upper',''),estimate.get('coverage',''),estimate.get('status',''),*versions,warning]
            def safe(v):
                text='' if v is None else str(v)
                return "'"+text if text.lstrip().startswith(('=','+','-','@')) or text.startswith(('\t','\r')) else text
            writer.writerow([safe(v) for v in values])
        if view in {'facts','all'}:
            answers=(report['submission'].get('fact') or {}).get('answers',{})
            for screen in questionnaire.get('screens',[]):
                for field in screen.get('fields',[]):
                    key=field.get('id');kind=field.get('type');value=answers.get(key)
                    if kind not in {'numeric_slider','single_select','multiselect','tag_multiselect'}:continue
                    allowed={'unknown','not_applicable','declined','none'}
                    options=field.get('options') or {}
                    allowed.update(options if isinstance(options,(dict,list)) else [])
                    reference=questionnaire.get(field.get('options_ref',''),{})
                    if isinstance(reference,dict):allowed.update(reference)
                    if kind=='numeric_slider' and type(value) in (int,float) and math.isfinite(value):emit('fact',key,value)
                    elif isinstance(value,str) and value in allowed:emit('fact',key,value)
                    elif isinstance(value,list) and all(isinstance(v,str) and v in allowed for v in value):emit('fact',key,json.dumps(value,ensure_ascii=False))
                    elif value is None:emit('fact',key,'',{'status':'missing'})
        if view in {'components','all'}:
            for key,estimate in result.get('components',{}).items():emit('component',key,estimate['value'],estimate)
        if view in {'profiles','all'}:
            for key,estimate in result.get('axes',{}).items():emit('calculated_profile',key,estimate['value'],estimate)
            for kind,values in [('confirmed_profile',report['submission'].get('current',[])),('target_profile',report['submission'].get('target',[]))]:
                for index,value in enumerate(values):emit(kind,str(index+1),value)
            current=report['submission'].get('current',[]);target=report['submission'].get('target',[])
            if len(current)==len(target)==5:emit('effort','total',sum(target)-sum(current))
    return ('\ufeff'+out.getvalue()).encode('utf-8')

def summarize(values,maximum):
    valid=sorted(v for v in values if v is not None)
    if len(valid)<5:return {'suppressed':True}
    def quantile(p):
        if not valid:return None
        at=(len(valid)-1)*p;lo=int(at);hi=math.ceil(at)
        return valid[lo]+(valid[hi]-valid[lo])*(at-lo)
    return {'total':len(values),'valid':len(valid),'missing':len(values)-len(valid),'completeness':len(valid)/len(values) if values else 0,
        'mean':statistics.mean(valid) if valid else None,'median':quantile(.5),'q1':quantile(.25),'q3':quantile(.75),
        'distribution':[{'from':maximum*i/5,'to':maximum*(i+1)/5,'count':sum(maximum*i/5<=v<maximum*(i+1)/5 or i==4 and v==maximum for v in valid)} for i in range(5)]}

def aggregate(db,project_id,filters):
    groups={}
    for p in records(db,project_id,filters):
        calc=p['report']['factAssessment']['calculation'];result=calc['result']
        key=tuple(result[k] for k in ('questionnaireVersion','methodologyVersion','aggregationVersion'))+(digest(calc['methodology']),digest(calc['questionnaire']))
        groups.setdefault(key,[]).append(calc)
    output=[]
    for version,items in groups.items():
        if len(items)<5:output.append({'version':version,'suppressed':True});continue
        maximum=items[0]['methodology']['scaleMaximum']
        metrics={kind:{key:summarize([r['result'][kind][key]['value'] for r in items],maximum) for key in items[0]['result'][kind]} for kind in ('axes','components','indicators')}
        output.append({'version':version,'suppressed':False,'count':len(items),**metrics})
    return {'schema':'prisma5-aggregate/1','data_scope':'crm_canonical_archive','minimum_group_size':5,'groups':output}
