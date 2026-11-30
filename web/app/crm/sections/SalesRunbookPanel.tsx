'use client';

import { PORTAL_URLS } from '../portals';
import type { Row } from '../types';

export function SalesRunbookPanel({data, compact = false}: {data: Row | null; compact?: boolean}) {
  if (!data) return <section className="panel sales-runbook"><p>Загружаем состояние платежей и писем…</p></section>;
  const gates = (data.gates || {}) as Row;
  const links = (data.links || {}) as Row;
  const rows = [
    ['robokassa_live', 'Приём платежей'],
    ['production_mail', 'Служебные письма'],
    ['production_marketing', 'Рассылки'],
    ['sandbox_payments', 'Тестовые платежи'],
  ];
  return <section className={`panel sales-runbook${compact ? ' compact-runbook' : ''}`} aria-label="Платежи и письма">
    <h2>Платежи и письма</h2>
    <ul className="checklist runbook-gates">{rows.map(([key,label]) => <li key={key}>
      <span className="badge">{gates[key]?.on ? 'Включено' : 'Выключено'}</span><b>{label}</b>
    </li>)}</ul>
    <div className="runbook-links">
      <a href={String(links.payments || '/crm/#payments')}>Платежи ↗</a>
      <a href={String(links.signal || PORTAL_URLS.signal + '/')} target="_blank" rel="noreferrer">Сообщения ↗</a>
      <a href={String(links.lms || PORTAL_URLS.lms + '/')} target="_blank" rel="noreferrer">Обучение ↗</a>
      <a href="/crm/help/course-launch/">Помощь с запуском ↗</a>
    </div>
  </section>;
}
