"""Labels come from the questionnaire frozen with the report, never today's editor."""
AXES=['Коммуникационные ресурсы','Личная востребованность','Эффективность и технологии','Вклад в бизнес','Смысловое влияние']
MISSING={'unknown':'Не отслеживаю','not_applicable':'Не относится к моей деятельности','declined':'Не хочу сообщать','none':'Нет'}


def prizma_answers(report):
    submission=report.get('submission',{});content=(report.get('study') or {}).get('content',{});rows=[]
    for key,prefix in [('current','Сейчас'),('target','План на 2027 год')]:
        values=submission.get(key)
        if isinstance(values,list):
            for index,value in enumerate(values):rows.append({'question':prefix+' · '+(AXES[index] if index<len(AXES) else 'Направление '+str(index+1)),'value':value})
    questions=report.get('answerQuestions') or [q.get('title','') for q in content.get('open',[])]
    for index,value in enumerate(submission.get('answers',[])):
        rows.append({'question':questions[index] if index<len(questions) else 'Открытый вопрос '+str(index+1),'value':value})
    metric=submission.get('metric') or {}
    for key,label in [('name','Показатель'),('method','Как измеряется результат'),('unit','Единица измерения'),('base','Значение сейчас'),('target','План на 2027 год')]:
        if key in metric:rows.append({'question':label,'value':metric[key]})
    fact=report.get('factAssessment') or {};schema=fact.get('questionnaire') or (fact.get('calculation') or {}).get('questionnaire') or {}
    answers=(submission.get('fact') or {}).get('answers',{})
    fields={field['id']:field for screen in schema.get('screens',[]) for field in screen.get('fields',[]) if field.get('id')}
    for index,(key,value) in enumerate(answers.items()):
        field=fields.get(key,{})
        options=field.get('options') or {}
        if isinstance(options,list):options={v:v for v in options}
        if field.get('options_ref'):
            options={k:v.get('label',k) for k,v in schema.get(field['options_ref'],{}).items() if isinstance(v,dict)}
        def display(v):
            if isinstance(v,str):return MISSING.get(v,options.get(v,v))
            return v
        rows.append({'question':field.get('label') or 'Вопрос ФАКТ '+str(index+1),'value':[display(v) for v in value] if isinstance(value,list) else display(value)})
    return rows
