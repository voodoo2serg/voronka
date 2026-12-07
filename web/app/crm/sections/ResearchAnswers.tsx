import type {Row} from '../types';

const LABELS:Record<string,string>={current:'Текущее положение',target:'План на 2027 год',goals:'Цели',answers:'Ответы',openAnswers:'Открытые вопросы',metrics:'Показатели',name:'Показатель',unit:'Единица измерения',baseline:'Значение сейчас',planned:'План на 2027 год',measurement:'Как измеряется результат',itu:'Индекс трансформационных усилий',budget:'Бюджет изменений',have:'Коммуникационные ресурсы',cost:'Личная востребованность',can:'Эффективность и технологии',create:'Вклад в бизнес',influence:'Смысловое влияние',employment:'Модель занятости',specialization:'Специализация',interests:'Профессиональные интересы',territories:'Смысловые территории'};
function valueText(value:unknown):string {
  if(value===null||value===undefined)return 'Нет ответа';
  if(value===true)return 'Да';if(value===false)return 'Нет';
  if(Array.isArray(value))return value.map(valueText).join('; ');
  if(typeof value==='object')return Object.entries(value as Row).map(([key,v])=>`${LABELS[key]||key}: ${valueText(v)}`).join('; ');
  return String(value);
}
export function ResearchAnswers({row}:{row:Row}) {
  if(row.display_answers?.length)return <dl className="research-answers">{row.display_answers.map((answer:Row,index:number)=><div key={index}><dt>{answer.question}</dt><dd>{valueText(answer.value)}</dd></div>)}</dl>;
  const questions=new Map((row.questions||[]).map((q:Row)=>[q.id,q.title]));
  return <dl className="research-answers">{Object.entries(row.answers||{}).map(([key,value],i)=><div key={key}><dt>{String(questions.get(key)||LABELS[key]||`Ответ ${i+1}`)}</dt><dd>{valueText(value)}</dd></div>)}</dl>;
}
