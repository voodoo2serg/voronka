'use client';

import { sections, sectionHints } from '../constants';
import { PORTAL_URLS } from '../portals';

/** In-app tester help — authed staff chrome only (VR-381). */
export function SystemHelpModal({ onClose }: { onClose: () => void }) {
  return (
    <div className="modal-layer" onClick={onClose}>
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby="system-help-title"
        className="modal system-help-modal"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="panel-title">
          <h2 id="system-help-title">О системе</h2>
          <button type="button" aria-label="Закрыть справку" onClick={onClose}>
            ✕
          </button>
        </div>

        <div className="system-help-body">
          <section><h3>Рабочая книга Соло-PR</h3><p><a href="https://cms.solo-pr.ru/help/workbook" target="_blank" rel="noopener noreferrer">Подробные инструкции по бизнес-процессам →</a></p></section>
          <section><h3>Пошаговая работа организатора</h3><p><a href="/crm/help/course-launch/" target="_blank" rel="noreferrer">Курс: анкета, материалы, четыре услуги, оплата, вход в Обучение и сертификат →</a></p></section>
          <section>
            <h3>Общее описание</h3>
            <p>
              <strong>Автоматизация Клиенты и продажи</strong> — sales HQ стека Solo-PR:{' '}
              <a href={PORTAL_URLS.crm + '/crm/'} target="_blank" rel="noreferrer">
                crm.solo-pr.ru
              </a>
              . Здесь живут <strong>клиент</strong>, деньги (заказ/оплата),{' '}
              <strong>право доступа</strong> и операторская <strong>История</strong>. Вход только через
              Единый вход (
              <a href="https://auth.solo-pr.ru/" target="_blank" rel="noreferrer">
                auth.solo-pr.ru
              </a>
              ).
            </p>
            <p>
              Соседние продукты: Сообщения (
              <a href={PORTAL_URLS.signal} target="_blank" rel="noreferrer">
                signal.vodopetov.ru
              </a>
              ) — CE и медиатека; Обучение (
              <a href={PORTAL_URLS.lms} target="_blank" rel="noreferrer">
                lms.solo-pr.ru
              </a>
              ) / OpenOlat (
              <a href="https://learn.solo-pr.ru/" target="_blank" rel="noreferrer">
                learn.solo-pr.ru
              </a>
              ) — курс; Solo-PR Сайт (
              <a href={PORTAL_URLS.public} target="_blank" rel="noreferrer">
                solo-pr.ru
              </a>
              ) — сайт. ▦ в шапке переключает сервисы без передачи токенов. Ops-боты:{' '}
              <a href={PORTAL_URLS.voronka + '/ops/'} target="_blank" rel="noreferrer">
                voronka.solo-pr.ru/ops
              </a>{' '}
              (не браузерный Единый вход-вход Клиенты и продажи).
            </p>
          </section>

          <section>
            <h3>Главное меню</h3>
            <p className="fine">Левая навигация Клиенты и продажи (после входа). Каждый пункт — отдельный рабочий раздел.</p>
            <dl className="system-help-menu">
              {sections.map(([id, label]) => (
                <div key={id}>
                  <dt>{label}</dt>
                  <dd>{sectionHints[id] || 'Раздел Клиенты и продажи.'}</dd>
                </div>
              ))}
            </dl>
            <ul className="system-help-chrome">
              <li>
                <strong>▦ Сервисы</strong> — каталог платформы (сайт / админка по роли). Не передаёт
                пароли и токены.
              </li>
              <li>
                <strong>Выйти</strong> — завершает сессию Клиенты и продажи (BFF logout).
              </li>
              <li>
                <strong>Запустить цепочку / История</strong> — «Запустить цепочку» открывает
                конструктор (#today); История — клиенты / карточка с Историей.
              </li>
              <li>
                <strong>ПРОЕКТ · фильтр</strong> — ограничивает списки выбранным проектом (или «все»,
                если проектов нет).
              </li>
            </ul>
          </section>

          <section>
            <h3>Ключевые функции</h3>
            <ol className="system-help-keys">
              <li>
                <strong>клиент</strong> — единый человек в Клиенты и продажи (источник контактов/учеников). Карточка
                клиента в drawer: профиль, точки контакта, Единый вход-связь после Единый вход ученика. Email не
                мержит разных людей.
              </li>
              <li>
                <strong>Продукт → курс Обучение</strong> — в «Продукты» → «+ Продукт» / «Изменить» поле{' '}
                <em>Курс Обучение · externalId</em> пишется в <code>config.course_id</code> и в M2M
                «проект ↔ курс». Один курс может висеть на нескольких проектах; на Обзоре и в
                продуктах видно <em>имя Project</em>. При «Право доступа» на заказе ключ ресурса
                подставляется из этой привязки.
              </li>
              <li>
                <strong>право доступа</strong> — право на курс после оплаты/заказа. Клиенты и продажи выдаёт грант →
                outbox в Обучение/Сообщения; ученик открывает курс через{' '}
                <a href={PORTAL_URLS.lms + '/open'} target="_blank" rel="noreferrer">
                  lms.solo-pr.ru/open
                </a>
                .
              </li>
              <li>
                <strong>История</strong> — лента на карточке клиента: стадии{' '}
                <em>Оплата → Письмо → Открыть курс → Курс</em> (и касания). тестовый режим-оплата тоже
                видна без SSH.
              </li>
              <li>
                <strong>Оплата → курс</strong> — заказ/платёж → право доступа → письмо/CE → в Истории
                стадии Оплата / Письмо / «Открыть курс»; прогресс OpenOlat возвращается как{' '}
                <code>learning.*</code> в ту же История.
              </li>
            </ol>
            <p className="fine">
              Smoke для тестера: Единый вход в Клиенты и продажи → клиент с грантом → История показывает Оплату и «Открыть
              курс» → deep-link в Обучение/OpenOlat.
            </p>
          </section>
        </div>

        <div className="modal-footer">
          <button type="button" className="primary" onClick={onClose}>
            Закрыть
          </button>
        </div>
      </section>
    </div>
  );
}
