'use client';

import { useEffect, useState } from 'react';
import type { ApiFn, Row } from '../types';
import { money } from '../utils';
import YooKassaConnections from './YooKassaConnections';

export function PaymentsSection({
  data,
  api,
  busy,
  onBusy,
  onNotice,
  isOwner,
  pid,
  onProvidersChanged,
}: {
  data: Row | null;
  api: ApiFn;
  busy: boolean;
  onBusy: (fn: () => Promise<void>) => Promise<void>;
  onNotice: (v: string) => void;
  isOwner: boolean;
  pid: string;
  onProvidersChanged?: () => Promise<void> | void;
}) {
  const [creds, setCreds] = useState<Row | null>(null);
  const [alerts, setAlerts] = useState<Row[]>([]);
  const [ykChecks,setYkChecks]=useState<Row[]>([]);
  const [ykCheck,setYkCheck]=useState('');
  const [ykCheckError,setYkCheckError]=useState(false);
  const [rk, setRk] = useState({
    login: '',
    test_mode: true,
    test_password1: '',
    test_password2: '',
    hash: 'sha256',
    receipt_tax: 'none',
  });
  const [yk, setYk] = useState({
    enabled: false,
    shop_id: '',
    secret_key: '',
    receipt_mode: '',
    vat_code: '',
    return_url: 'https://solo-pr.ru/account',
  });
  const [alertKind, setAlertKind] = useState<'paid' | 'not_paid' | 'amount_threshold'>('paid');
  const [alertAmount, setAlertAmount] = useState('0');
  const [alertChannel, setAlertChannel] = useState<'telegram' | 'email' | 'both'>('telegram');

  async function loadOwnerExtras() {
    if (!isOwner) return;
    const [c, a] = await Promise.all([
      api('/payment-providers/credentials'),
      api('/staff-alert-rules'),
    ]);
    setCreds(c);
    setAlerts(a.items || []);
    const checks=await api('/payment-providers/yookassa/check-history');
    setYkChecks(checks.items||[]);
    const rf = c.robokassa?.fields || {};
    setRk((prev) => ({
      ...prev,
      test_mode: rf.test_mode !== false,
      hash: String(rf.hash || 'sha256'),
      receipt_tax: String(rf.receipt_tax || 'none'),
    }));
    const yf = c.yookassa?.fields || {};
    setYk((prev) => ({
      ...prev,
      enabled: Boolean(yf.enabled),
      receipt_mode: String(yf.receipt_mode || ''),
      vat_code: String(yf.vat_code || ''),
      return_url: String(yf.return_url || 'https://solo-pr.ru/account'),
    }));
  }

  useEffect(() => {
    void loadOwnerExtras().catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOwner]);

  if (!data) {
    return (
      <section className="panel">
        <p className="fine">Загрузка статуса платёжных провайдеров…</p>
      </section>
    );
  }
  const rkStatus = data.robokassa || {};
  const ykStatus = data.yookassa || {};
  const stats = data.stats || {};

  async function afterSave() {
    await loadOwnerExtras();
    if (onProvidersChanged) await onProvidersChanged();
  }

  return (
    <>
    {isOwner&&pid&&<YooKassaConnections api={api} pid={pid}/>}
    <div className="two-column">
      <section className="panel" style={{ gridColumn: '1 / -1' }}>
        <p className="fine">
          Учётные данные Robokassa и ЮKassa можно ввести здесь или в{' '}
          <a href="#connections">Подключениях</a> — оба пути пишут в один подключения и сразу доступны
          обработчикам оплаты. Для ЮKassa заполните здесь настройки чеков и сначала проверьте подключение.
        </p>
      </section>
      <section className="panel">
        <div className="panel-title">
          <h2>Robokassa</h2>
          <span className={rkStatus.ready ? 'badge good' : 'badge'}>{rkStatus.ready ? 'Готов к режиму' : 'Не готов'}</span>
        </div>
        <dl className="status-dl">
          <dt>Login</dt>
          <dd>{rkStatus.login_set ? 'задан' : 'не задан'}</dd>
          <dt>Режим</dt>
          <dd>{rkStatus.mode === 'live' ? 'Боевой' : 'Тест / песочница'}</dd>
          <dt>Пароли режима</dt>
          <dd>{rkStatus.passwords_set ? 'заданы' : 'не заданы'}</dd>
          <dt>ROBOKASSA_LIVE_READY</dt>
          <dd>{rkStatus.live_ready ? '1' : '0'}</dd>
          <dt>ResultURL</dt>
          <dd className="mono">{String(rkStatus.result_url || '')}</dd>
          <dt>FailURL</dt>
          <dd className="mono">{String(rkStatus.fail_url || '')}</dd>
        </dl>
        {isOwner && (
          <form
            className="creds-form"
            onSubmit={(e) => {
              e.preventDefault();
              void onBusy(async () => {
                const fields: Record<string, string> = {
                  test_mode: rk.test_mode ? '1' : '0',
                  hash: rk.hash,
                  receipt_tax: rk.receipt_tax,
                };
                if (rk.login.trim()) fields.login = rk.login.trim();
                if (rk.test_password1.trim()) fields.test_password1 = rk.test_password1.trim();
                if (rk.test_password2.trim()) fields.test_password2 = rk.test_password2.trim();
                await api('/payment-providers/credentials', 'PUT', {
                  provider: 'robokassa',
                  fields,
                  project_id: pid || undefined,
                });
                onNotice('Robokassa: сохранено в подключения (секреты не показываются)');
                setRk((p) => ({ ...p, login: '', test_password1: '', test_password2: '' }));
                await afterSave();
              });
            }}
          >
            <h3>Учётные данные</h3>
            <label>
              Login магазина
              <input
                value={rk.login}
                onChange={(e) => setRk({ ...rk, login: e.target.value })}
                placeholder={rkStatus.login_set ? 'задан — оставьте пустым' : ''}
              />
            </label>
            <label>
              Тестовый пароль #1
              <input
                type="password"
                value={rk.test_password1}
                onChange={(e) => setRk({ ...rk, test_password1: e.target.value })}
              />
            </label>
            <label>
              Тестовый пароль #2
              <input
                type="password"
                value={rk.test_password2}
                onChange={(e) => setRk({ ...rk, test_password2: e.target.value })}
              />
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={rk.test_mode}
                onChange={(e) => setRk({ ...rk, test_mode: e.target.checked })}
              />
              Песочница (ROBOKASSA_TEST=1)
            </label>
            <label>
              Hash
              <select value={rk.hash} onChange={(e) => setRk({ ...rk, hash: e.target.value })}>
                <option value="md5">md5</option>
                <option value="sha256">sha256</option>
                <option value="sha512">sha512</option>
              </select>
            </label>
            <button className="primary" disabled={busy}>
              Сохранить Robokassa
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                void onBusy(async () => {
                  const r = await api('/payment-providers/robokassa/test-ping', 'POST');
                  onNotice(r.ok ? 'Ping OK — credentials режима на месте' : 'Ping: не хватает login/паролей');
                  await afterSave();
                })
              }
            >
              Test ping
            </button>
          </form>
        )}
        <p className="fine">
          В ЛК Robokassa укажите ResultURL и FailURL выше. Секреты не показываются.{' '}
          <code>ROBOKASSA_LIVE_READY</code> не включается из UI.
        </p>
      </section>
      <div>
        <section className="panel">
          <div className="panel-title">
            <h2>ЮKassa</h2>
            <span className={ykStatus.ready ? 'badge good' : 'badge'}>{ykStatus.adapter || 'webhook_v1'}</span>
          </div>
          <p className="muted">{String(ykStatus.note || '')}</p>
          <dl className="status-dl">
            <dt>приём событий</dt>
            <dd className="mono">{String(ykStatus.webhook_url || '')}</dd>
            <dt>Создание платежей</dt>
            <dd>{ykStatus.enabled ? '1' : '0'}</dd>
            <dt>Готовность</dt>
            <dd>{ykStatus.ready ? 'Настройки заполнены; проверьте подключение' : (ykStatus.blockers || []).join('. ')}</dd>
          </dl>
          {isOwner && (
            <form
              className="creds-form"
              onSubmit={(e) => {
                e.preventDefault();
                void onBusy(async () => {
                  const fields: Record<string, string> = {
                    enabled: yk.enabled ? '1' : '0',
                    receipt_mode: yk.receipt_mode, vat_code: yk.vat_code, return_url: yk.return_url,
                  };
                  if (yk.shop_id.trim()) fields.shop_id = yk.shop_id.trim();
                  if (yk.secret_key.trim()) fields.secret_key = yk.secret_key.trim();

                  await api('/payment-providers/credentials', 'PUT', {
                    provider: 'yookassa',
                    fields,
                    project_id: pid || undefined,
                  });
                  onNotice('ЮKassa: учётные данные сохранены');
                  setYk((p) => ({ ...p, shop_id: '', secret_key: '' }));
                  await afterSave();
                });
              }}
            >
              <h3>Учётные данные</h3>
              <label>
                Shop ID — только цифры
                <input inputMode="numeric" autoComplete="off" placeholder={creds?.yookassa?.fields?.shop_id?'ID сохранён; оставьте пустым для сохранения':'Например, 520506'} value={yk.shop_id} onChange={(e) => setYk({ ...yk, shop_id: e.target.value })} />
              </label>
              <label>
                Secret key
                <input
                  type="password"
                  autoComplete="new-password"
                  placeholder={creds?.yookassa?.fields?.secret_key?'Ключ сохранён':'Вставьте оригинальный API-ключ'}
                  value={yk.secret_key}
                  onChange={(e) => setYk({ ...yk, secret_key: e.target.value })}
                />
              </label>
              <p className="fine">Ключ хранится на сервере и не возвращается в браузер. Пустое поле сохраняет ранее введённый ключ. Подпись приём событий вводить не нужно.</p>
              <p className="fine">Нужны shopId и ключ одного магазина для приёма оплат. AgentID шлюза выплат здесь не подходит. Ключ вставляется как есть, без кавычек, обратных слешей и экранирования подчёркиваний. Тестовый магазин определяется ответом ЮKassa.</p>
              <label>Формирование чеков
                <select aria-label="Формирование чеков" value={yk.receipt_mode} onChange={e => setYk({...yk, receipt_mode: e.target.value})}>
                  <option value="">Выберите способ</option>
                  <option value="provider">Чеки от ЮKassa / касса, подключённая к ЮKassa</option>
                  <option value="external">Чеки формируются отдельной системой</option>
                  <option value="not_required">Чек не требуется для моего режима деятельности</option>
                </select>
              </label>
              {yk.receipt_mode === 'provider' && <label>Ставка НДС
                <select aria-label="Ставка НДС" value={yk.vat_code} onChange={e => setYk({...yk, vat_code: e.target.value})}>
                  <option value="">Выберите ставку</option>
                  {[[1, 'Без НДС'], [2, 'НДС 0%'], [3, 'НДС 10%'], [4, 'НДС 20% (историческая)'], [5, 'НДС 10/110'], [6, 'НДС 20/120 (историческая)'], [7, 'НДС 5%'], [8, 'НДС 7%'], [9, 'НДС 5/105'], [10, 'НДС 7/107'], [11, 'НДС 22%'], [12, 'НДС 22/122']].map(([v,t]) => <option key={v} value={v}>{t}</option>)}
                </select>
              </label>}
              <label>Адрес возврата после оплаты
                <input type="url" value={yk.return_url} onChange={e => setYk({...yk, return_url: e.target.value})}/>
              </label>
              <p className="fine">При оплате курса передаётся чек предоплаты за услугу. Закрывающий чек после оказания услуги и возвраты оформляются отдельно.</p>
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={yk.enabled}
                  onChange={(e) => setYk({ ...yk, enabled: e.target.checked })}
                />
                Разрешить создание платежей (для рабочего магазина — реальные оплаты)
              </label>
              <button className="primary" disabled={busy}>
                Сохранить ЮKassa
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void onBusy(async () => {
                    setYkCheckError(false);setYkCheck('Проверяем сохранённые данные…');
                    try {
                      // Check newly entered credentials, without switching the payment gate.
                      if(yk.shop_id.trim()||yk.secret_key.trim()) {
                        const fields:Record<string,string>={};
                        if(yk.shop_id.trim())fields.shop_id=yk.shop_id.trim();
                        if(yk.secret_key.trim())fields.secret_key=yk.secret_key.trim();
                        await api('/payment-providers/credentials','PUT',{provider:'yookassa',fields,project_id:pid||undefined});
                        setYk(p=>({...p,shop_id:'',secret_key:''}));
                      }
                      const r = await api('/payment-providers/yookassa/test-ping', 'POST');
                      const result=r.ok ? `Ключ принят. ${r.test ? 'Тестовый' : 'Рабочий'} магазин; ${r.payments_enabled ? 'приём разрешён ЮKassa' : 'приём пока запрещён ЮKassa'}. Платёж не создавался.` : 'Подключение не подтверждено';
                      setYkCheck(result);onNotice('ЮKassa: '+result);
                    } catch(e) {setYkCheckError(true);setYkCheck((e as Error).message)}
                    await loadOwnerExtras();
                  })
                }
              >
                Проверить подключение
              </button>
              {ykCheck&&<p role={ykCheckError?'alert':'status'} className={ykCheckError?'notice error':'notice'}>{ykCheck}</p>}
              <p className="fine">Проверка сохраняет введённые ID и ключ, затем запрашивает настройки магазина. Она не создаёт платёж и не включает приём оплат.</p>
              <h3>Журнал проверок подключения</h3>
              {!ykChecks.length&&<p>Проверок пока нет. Нажмите «Проверить подключение».</p>}
              {ykChecks.map(c=><p key={c.id}><time>{new Date(c.at).toLocaleString('ru-RU')}</time> · <b>{c.ok?'Успешно':'Ошибка'}</b> · {c.note}{c.ok?` · ${c.test?'Тестовый':'Рабочий'} магазин`:''}</p>)}
            </form>
          )}
        </section>
        <section className="panel" style={{ marginTop: 22 }}>
          <div className="panel-title">
            <h2>Статистика платежей</h2>
          </div>
          <div className="metrics compact-metrics">
            <article>
              <p>Заказы</p>
              <strong>{String(stats.orders_count || 0)}</strong>
            </article>
            <article>
              <p>Поступления</p>
              <strong>{money(stats.received_minor)}</strong>
            </article>
            <article>
              <p>Возвраты</p>
              <strong>{money(stats.refunded_minor)}</strong>
            </article>
            <article>
              <p>Платежей</p>
              <strong>{String(stats.payments_count || 0)}</strong>
            </article>
          </div>
        </section>
        {isOwner && (
          <section className="panel" style={{ marginTop: 22 }}>
            <div className="panel-title">
              <h2>Оповещения владельцу</h2>
            </div>
            <form
              className="creds-form"
              onSubmit={(e) => {
                e.preventDefault();
                void onBusy(async () => {
                  await api('/staff-alert-rules', 'POST', {
                    kind: alertKind,
                    channel: alertChannel,
                    amount_minor: Number(alertAmount) || 0,
                    active: true,
                    project_id: pid || undefined,
                  });
                  onNotice('Правило оповещения создано');
                  await loadOwnerExtras();
                });
              }}
            >
              <label>
                Событие
                <select value={alertKind} onChange={(e) => setAlertKind(e.target.value as typeof alertKind)}>
                  <option value="paid">Оплачено</option>
                  <option value="not_paid">Не оплачено</option>
                  <option value="amount_threshold">Сумма ≥ N</option>
                </select>
              </label>
              <label>
                Канал
                <select
                  value={alertChannel}
                  onChange={(e) => setAlertChannel(e.target.value as typeof alertChannel)}
                >
                  <option value="telegram">Telegram</option>
                  <option value="email">Email</option>
                  <option value="both">Оба</option>
                </select>
              </label>
              {alertKind === 'amount_threshold' && (
                <label>
                  Порог (копейки)
                  <input value={alertAmount} onChange={(e) => setAlertAmount(e.target.value)} />
                </label>
              )}
              <button className="primary" disabled={busy}>
                Добавить правило
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void onBusy(async () => {
                    const r = await api('/staff-alert-rules/scan-unpaid', 'POST');
                    onNotice(`Скан неоплаченных: оповещений ${r.fired || 0}`);
                  })
                }
              >
                Скан неоплаченных
              </button>
            </form>
            <ul className="checklist">
              {alerts.map((a) => (
                <li key={String(a.id)}>
                  <span className={a.active ? 'badge good' : 'badge'}>{String(a.kind)}</span>{' '}
                  {String(a.channel)}
                  {a.kind === 'amount_threshold' ? ` · ≥ ${money(a.amount_minor)}` : ''}
                  <span className="constructor-actions" style={{ marginLeft: 8 }}>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void onBusy(async () => {
                          await api(`/staff-alert-rules/${a.id}`, 'PATCH', { active: !a.active });
                          onNotice(a.active ? 'Правило выключено' : 'Правило включено');
                          await loadOwnerExtras();
                        })
                      }
                    >
                      {a.active ? 'Выкл.' : 'Вкл.'}
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void onBusy(async () => {
                          const r = await api(`/staff-alert-rules/${a.id}/test`, 'POST');
                          const ok = Array.isArray(r.results)
                            ? r.results.some((x: Row) => x.state === 'sent')
                            : false;
                          onNotice(ok ? 'Тест: доставлено хотя бы в один канал' : 'Тест: канал не ответил (проверьте бот/Почта)');
                        })
                      }
                    >
                      Тест
                    </button>
                  </span>
                </li>
              ))}
            </ul>
            {creds?.live_money_note && <p className="fine">{String(creds.live_money_note)}</p>}
          </section>
        )}
      </div>
    </div>
    </>
  );
}
