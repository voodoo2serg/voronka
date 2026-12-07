'use client';

import { useEffect, useState } from 'react';
import {
  SIGNAL_MEDIA_LIBRARY_URL,
  crmConstructorSquareHref,
  signalMediaLibraryHref,
} from '../portals';
import type { ApiFn, Row } from '../types';
import {ChainRuns} from './ChainRuns';

type NodeRow = {
  id: string;
  kind: string;
  title: string;
  config: Record<string, unknown>;
  media_asset_id?: string | null;
  from_address?: string | null;
};

const DRAFT_STORAGE_PREFIX = 'crm-ctor-draft:';

type CtorDraft = {
  nodeId?: string;
  chainId?: string;
  name?: string;
  branchId?: string;
  revision?: number;
  isBase?: boolean;
  nodes?: NodeRow[];
  selectedIndex?: number | null;
};

function readDraft(pid: string): CtorDraft {
  if (typeof window === 'undefined' || !pid) return {};
  try {
    const raw = sessionStorage.getItem(DRAFT_STORAGE_PREFIX + pid);
    if (!raw) return {};
    return JSON.parse(raw) as CtorDraft;
  } catch {
    return {};
  }
}

function writeDraft(pid: string, draft: CtorDraft) {
  if (typeof window === 'undefined' || !pid) return;
  try {
    sessionStorage.setItem(DRAFT_STORAGE_PREFIX + pid, JSON.stringify(draft));
  } catch {
    /* ignore quota */
  }
}

/** Strip one-shot Signal return query (asset_id / content_kind) after attach. */
function clearReturnQueryParams() {
  if (typeof window === 'undefined') return;
  const url = new URL(window.location.href);
  let changed = false;
  for (const key of ['asset_id', 'content_kind']) {
    if (url.searchParams.has(key)) {
      url.searchParams.delete(key);
      changed = true;
    }
  }
  if (changed) {
    window.history.replaceState({}, '', url.pathname + url.search + url.hash);
  }
}

type MenuKey = string | null;

function uid() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `n-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

function nodeBody(node: NodeRow | undefined): string {
  if (!node) return '';
  return String(node.config.body || node.config.text || '');
}

function channelLabel(
  node: NodeRow | undefined,
  vaultEmail: Row[],
  vaultMessaging: Row[],
  vaultPayment: Row[],
): string {
  if (!node) return '—';
  const vid = String(node.config.from_vault_id || node.config.vault_id || '');
  if (node.kind === 'email') {
    const row = vaultEmail.find((v) => String(v.id) === vid);
    if (row) {
      const addr = (row.meta as Row)?.from_address;
      return addr ? String(addr) : String(row.label);
    }
    return node.from_address ? String(node.from_address) : 'Email · канал не выбран';
  }
  if (node.kind === 'telegram') {
    const row = vaultMessaging.find((v) => String(v.id) === vid);
    return row ? String(row.label) : 'Telegram · бот не выбран';
  }
  if (node.kind === 'payment') {
    const row = vaultPayment.find((v) => String(v.id) === vid);
    return row ? String(row.label) : 'Оплата · подключение не выбрано';
  }
  return String(node.kind);
}

function kindNeedsSender(kind: string): boolean {
  return kind === 'email' || kind === 'telegram' || kind === 'payment';
}

function kindHasActionDetails(kind: string): boolean {
  return kind === 'payment' || kind === 'code' || kind === 'wait';
}

/** Empty vault → short CTA to Подключения (no credential forms on #today). */
function VaultEmptyCta({ onOpenConnections }: { onOpenConnections?: () => void }) {
  if (onOpenConnections) {
    return (
      <p className="fine">
        Нет настроенных подключений.{' '}
        <button type="button" className="link" onClick={onOpenConnections}>
          Настроить в Подключениях
        </button>
      </p>
    );
  }
  return (
    <p className="fine">
      Нет настроенных подключений.{' '}
      <a href="#connections">Настроить в Подключениях</a>
    </p>
  );
}

export function ActionConstructorSection({
  api,
  pid,
  branches = [],
  busy,
  onBusy,
  onNotice,
  onOpenConnections,
  onOpenMediaLibrary,
  focusNodeId,
  focusChainId,
  pendingAssetId,
  pendingContentKind,
  onConsumedReturnAsset,
}: {
  api: ApiFn;
  pid: string;
  /** Project branches for CRM-R5 base-chain scope (optional Branch). */
  branches?: Row[];
  busy: boolean;
  onBusy: (fn: () => Promise<void>) => Promise<void>;
  onNotice: (v: string) => void;
  onOpenConnections?: () => void;
  /** B-02: open CRM media overlay in pickMode for the focused square. */
  onOpenMediaLibrary?: (nodeId: string) => void;
  /** CRM-R10: restore square from Signal return_to query. */
  focusNodeId?: string | null;
  focusChainId?: string | null;
  /** CRM-R10: asset picked in Signal — attach to focusNodeId square. */
  pendingAssetId?: string | null;
  pendingContentKind?: string | null;
  onConsumedReturnAsset?: () => void;
}) {
  const [meta, setMeta] = useState<Row | null>(null);
  const [chains, setChains] = useState<Row[]>([]);
  const [baseChain, setBaseChain] = useState<Row | null>(null);
  const [chainId, setChainId] = useState('');
  const [revision, setRevision] = useState(1);
  const [name, setName] = useState('Новая цепочка');
  const [branchId, setBranchId] = useState('');
  const [isBase, setIsBase] = useState(false);
  const [nodes, setNodes] = useState<NodeRow[]>([]);
  const [dryEmail, setDryEmail] = useState('');
  const [dryTg, setDryTg] = useState('');
  const [dryResult, setDryResult] = useState<Row | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editorFocus, setEditorFocus] = useState<'message' | 'action'>('message');
  const [plusOpenAt, setPlusOpenAt] = useState<MenuKey>(null);
  const [pendingFocusNode, setPendingFocusNode] = useState<string | null>(null);
  const [draftRestored, setDraftRestored] = useState(false);

  async function refresh() {
    if (!pid) return;
    const [m, list] = await Promise.all([
      api(`/constructor/meta?project_id=${encodeURIComponent(pid)}`),
      api(`/projects/${pid}/action-chains`),
    ]);
    setMeta(m);
    setChains(list.items || []);
    setBaseChain((list.base_chain as Row | null) || null);
  }

  function persistDraft(extra: Partial<CtorDraft> = {}) {
    const nodeId =
      extra.nodeId ||
      (selected !== null ? nodes[selected]?.id : undefined) ||
      pendingFocusNode ||
      undefined;
    writeDraft(pid, {
      nodeId,
      chainId: extra.chainId ?? chainId,
      name: extra.name ?? name,
      branchId: extra.branchId ?? branchId,
      revision: extra.revision ?? revision,
      isBase: extra.isBase ?? isBase,
      nodes: extra.nodes ?? nodes,
      selectedIndex: extra.selectedIndex !== undefined ? extra.selectedIndex : selected,
    });
  }

  useEffect(() => {
    const draft = readDraft(pid);
    const nodeHint = (focusNodeId || draft.nodeId || '').trim() || null;
    const chainHint = (focusChainId || draft.chainId || '').trim() || null;
    if (draft.nodes && Array.isArray(draft.nodes) && draft.nodes.length) {
      setNodes(draft.nodes);
      setName(String(draft.name || 'Новая цепочка'));
      setRevision(Number(draft.revision) || 1);
      setBranchId(draft.branchId ? String(draft.branchId) : '');
      setIsBase(Boolean(draft.isBase));
      if (draft.chainId) setChainId(String(draft.chainId));
      setDraftRestored(true);
    }
    if (nodeHint) setPendingFocusNode(nodeHint);
    if (chainHint) setChainId(chainHint);
    void onBusy(refresh);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pid, focusNodeId, focusChainId]);

  /** CRM-R10: after Signal return_to, load saved chain then focus the square. */
  useEffect(() => {
    if (draftRestored) return;
    if (!chains.length || !chainId || !pendingFocusNode) return;
    if (nodes.length) return;
    const row = chains.find((c) => String(c.id) === chainId);
    if (!row) return;
    setName(String(row.name));
    setRevision(Number(row.revision) || 1);
    setBranchId(row.branch_id ? String(row.branch_id) : '');
    setIsBase(Boolean(row.is_base));
    const loaded = Array.isArray(row.nodes) ? (row.nodes as NodeRow[]) : [];
    setNodes(loaded);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chains, chainId, pendingFocusNode, draftRestored]);

  useEffect(() => {
    if (!pendingFocusNode || !nodes.length) return;
    const idx = nodes.findIndex((n) => String(n.id) === pendingFocusNode);
    if (idx >= 0) {
      setSelected(idx);
      setEditorFocus('message');
      setEditorOpen(true);
      persistDraft({ nodeId: pendingFocusNode, selectedIndex: idx });
      setPendingFocusNode(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingFocusNode, nodes]);

  function selectStep(index: number, focus: 'message' | 'action' = 'message') {
    setSelected(index);
    setEditorFocus(focus);
    setEditorOpen(true);
    setPlusOpenAt(null);
    const node = nodes[index];
    if (node) persistDraft({ nodeId: node.id, selectedIndex: index });
  }

  function attachMediaToNode(
    nodeId: string,
    assetId: string,
    contentKind?: string | null,
  ) {
    const idx = nodes.findIndex((n) => String(n.id) === nodeId);
    if (idx < 0) return false;
    const kind = (contentKind || '').trim();
    setNodes((prev) =>
      prev.map((n, i) =>
        i === idx
          ? {
              ...n,
              media_asset_id: assetId,
              config: {
                ...n.config,
                ...(kind ? { content_kind: kind, media_content_kind: kind } : {}),
              },
            }
          : n,
      ),
    );
    setSelected(idx);
    setEditorOpen(true);
    setEditorFocus('message');
    persistDraft({ nodeId, selectedIndex: idx });
    void api(`/projects/${pid}/materials/${assetId}`).then(material=>{
      setNodes(prev=>prev.map(n=>n.id===nodeId&&n.media_asset_id===assetId?{...n,config:{...n.config,material_revision:material.revision||0,...(!n.config.body&&material.body_text?{body:material.body_text,text:material.body_text}:{})}}:n));
    }).catch(()=>onNotice('Не удалось открыть выбранный материал. Повторите выбор.'));
    onNotice('Материал выбран');
    return true;
  }

  /** CRM-R10: Signal return / overlay pick → attach asset_id to square. */
  useEffect(() => {
    const asset = (pendingAssetId || '').trim();
    if (!asset || !nodes.length) return;
    const nodeId = (focusNodeId || pendingFocusNode || '').trim();
    if (!nodeId) return;
    if (!attachMediaToNode(nodeId, asset, pendingContentKind)) return;
    clearReturnQueryParams();
    onConsumedReturnAsset?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingAssetId, pendingContentKind, nodes.length, focusNodeId]);

  function mediaHrefForNode(nodeId: string | null | undefined): string {
    const returnTo = crmConstructorSquareHref({
      project: pid,
      node: nodeId || undefined,
      chain: chainId || undefined,
    });
    return (
      signalMediaLibraryHref({ project: pid, returnTo }) ||
      String(meta?.media_library_url || '') ||
      SIGNAL_MEDIA_LIBRARY_URL
    );
  }

  const nodeKinds = ((meta?.node_kinds as Row[] | undefined) || []).filter((k) => k?.id);
  const paymentProviders = (meta?.payment_providers as Row[] | undefined) || [];
  const tariffModes = (meta?.tariff_modes as Row[] | undefined) || [];

  function addNodeKind(kindId: string, atIndex?: number) {
    const kindMeta = nodeKinds.find((k) => String(k.id) === kindId);
    const label = kindMeta?.label ? String(kindMeta.label) : kindId;
    const next: NodeRow = {
      id: uid(),
      kind: kindId,
      title: label,
      config: {
        ...(kindId === 'payment' ? { provider: 'robokassa', tariff_mode: 'fixed' } : {}),
      },
      media_asset_id: null,
      from_address: null,
    };
    setNodes((prev) => {
      if (atIndex === undefined) return [...prev, next];
      const insertAt = Math.max(0, Math.min(prev.length, atIndex + 1));
      const copy = [...prev];
      copy.splice(insertAt, 0, next);
      return copy;
    });
    const newIndex =
      atIndex === undefined ? nodes.length : Math.max(0, Math.min(nodes.length, atIndex + 1));
    setSelected(newIndex);
    setEditorFocus('message');
    setEditorOpen(true);
    setPlusOpenAt(null);
  }

  function updateNode(index: number, patch: Partial<NodeRow>) {
    setNodes((prev) => prev.map((n, i) => (i === index ? { ...n, ...patch } : n)));
  }

  function removeNode(index: number) {
    setNodes((prev) => prev.filter((_, i) => i !== index));
    setSelected((cur) => {
      if (cur === null) return null;
      if (cur === index) {
        setEditorOpen(false);
        return null;
      }
      return cur > index ? cur - 1 : cur;
    });
  }

  function baseScopeLabel(bid: string | null | undefined) {
    if (!bid) return 'проекта';
    const br = branches.find((b) => String(b.id) === String(bid));
    return br ? `ветки «${String(br.name)}»` : 'ветки';
  }

  async function persistChain() {
    const body={name,nodes,branch_id:branchId||null};
    const row=chainId?await api(`/action-chains/${chainId}`,'PATCH',{...body,branch_id:branchId||'',revision}):await api(`/projects/${pid}/action-chains`,'POST',body);
    setRevision(row.revision);setChainId(row.id);setIsBase(!!row.is_base);setBranchId(row.branch_id||'');return row;
  }
  async function saveChain(){await onBusy(async()=>{await persistChain();await refresh();onNotice('Цепочка сохранена')})}
  async function publishChain(){await onBusy(async()=>{const saved=await persistChain();const row=await api(`/action-chains/${saved.id}/publish`,'POST');setRevision(row.revision);onNotice('Версия цепочки опубликована. Текущие запуски сохраняют свою версию.');await refresh()})}
  async function validateChain(){await onBusy(async()=>{const saved=await persistChain();await api(`/action-chains/${saved.id}/validate`,'POST');onNotice('План проверен. Сообщения не отправлялись.')})}

  async function dryRun() {
    await onBusy(async () => {
      if (!chainId) throw new Error('Сначала сохраните цепочку');
      if (!dryEmail.trim() && !dryTg.trim()) {
        throw new Error('Укажите email и/или Telegram для проверки');
      }
      const r = await api(`/action-chains/${chainId}/dry-run`, 'POST', {
        email: dryEmail,
        telegram: dryTg,
      });
      setDryResult(r);
      const status = String(r.status || (r.ok ? 'ok' : 'fail'));
      const msg = String(r.status_message || (r.ok ? 'Принято сервисом' : 'Не доставлено'));
      if (status === 'ok') onNotice(`Проверка: ${msg}`);
      else if (status === 'partial') onNotice(`Проверка (частично): ${msg}`);
      else onNotice(`Проверка не прошла: ${msg}`);
    });
  }

  /** B-02 primary: CRM overlay pick for this square. */
  function openMediaOverlay(nodeId: string) {
    setPlusOpenAt(null);
    const idx = nodes.findIndex((n) => n.id === nodeId);
    if (idx >= 0) selectStep(idx, 'message');
    else persistDraft({ nodeId });
    if (onOpenMediaLibrary) {
      onOpenMediaLibrary(nodeId);
      return;
    }
    openSignalMedia(nodeId);
  }

  /** Empty-canvas / toolbar: browse media in CRM (or Signal tab) — never CMS cart. */
  function openMediaBrowse() {
    setPlusOpenAt(null);
    if (current?.id) {
      openMediaOverlay(current.id);
      return;
    }
    if (onOpenMediaLibrary) {
      onOpenMediaLibrary('');
      return;
    }
    window.open(mediaHrefForNode(null), '_blank', 'noopener');
  }

  /** CRM-R10: Signal SSO same-tab (return_to carries node; draft in sessionStorage). */
  function openSignalMedia(nodeId: string) {
    setPlusOpenAt(null);
    persistDraft({ nodeId });
    const href = mediaHrefForNode(nodeId);
    window.location.assign(href);
  }

  const current = selected !== null ? nodes[selected] : undefined;
  const vaultEmail = (meta?.vault_email as Row[] | undefined) || [];
  const vaultPayment = (meta?.vault_payment as Row[] | undefined) || [];
  const vaultMessaging = (meta?.vault_messaging as Row[] | undefined) || [];
  const mediaUrl = mediaHrefForNode(current?.id);
  const needsChannel =
    current && (current.kind === 'email' || current.kind === 'telegram' || current.kind === 'payment');
  const showEmptyGuide = !nodes.length;
  const previewChannel = channelLabel(current, vaultEmail, vaultMessaging, vaultPayment);
  const previewBody = nodeBody(current);

  function TypeMenu({
    menuKey,
    afterIndex,
    testId,
  }: {
    menuKey: string;
    afterIndex?: number;
    testId?: string;
  }) {
    const open = plusOpenAt === menuKey;
    return (
      <div className="constructor-plus-wrap">
        <button
          type="button"
          className="constructor-plus"
          title="Добавить шаг справа"
          aria-label="Добавить шаг справа"
          aria-expanded={open}
          aria-haspopup="menu"
          data-testid={testId}
          onClick={() => setPlusOpenAt((cur) => (cur === menuKey ? null : menuKey))}
        >
          +
        </button>
        {open && (
          <div className="constructor-plus-menu" role="menu" aria-label="Типы шагов">
            {nodeKinds.length ? (
              nodeKinds.map((kind) => (
                <button
                  key={String(kind.id)}
                  type="button"
                  role="menuitem"
                  onClick={() => addNodeKind(String(kind.id), afterIndex)}
                >
                  <b>{String(kind.label || kind.id)}</b>
                  
                </button>
              ))
            ) : (
              <p className="fine" role="menuitem">
                Типы шагов загружаются…
              </p>
            )}
          </div>
        )}
      </div>
    );
  }

  function TopMenu({ index, node }: { index: number; node: NodeRow }) {
    const menuKey = `top-${node.id}`;
    const open = plusOpenAt === menuKey;
    const squareMediaUrl = mediaHrefForNode(node.id);
    return (
      <div className="constructor-plus-wrap constructor-plus-top">
        <button
          type="button"
          className="constructor-plus constructor-plus-sm"
          title="Текст, медиа или детали действия"
          aria-label="Текст, медиа или детали действия"
          aria-expanded={open}
          aria-haspopup="menu"
          onClick={() => setPlusOpenAt((cur) => (cur === menuKey ? null : menuKey))}
        >
          +
        </button>
        {open && (
          <div className="constructor-plus-menu constructor-plus-menu-top" role="menu" aria-label="Содержимое шага">
            <button
              type="button"
              role="menuitem"
              onClick={() => selectStep(index, 'message')}
            >
              <b>Текст / детали</b>
              <small>Сообщение и пауза</small>
            </button>
            <button
              type="button"
              role="menuitem"
              data-testid="square-media-library"
              onClick={() => openMediaOverlay(node.id)}
            >
              <b>Медиатека</b>
              <small>Файл из Сообщения (Единый вход)</small>
            </button>
            <a
              href={squareMediaUrl}
              role="menuitem"
              className="constructor-plus-menu-link"
              data-testid="square-media-sso"
              onClick={(e) => {
                e.preventDefault();
                openSignalMedia(node.id);
              }}
            >
              <b>Открыть в Сообщения</b>
              <small>Единый вход · вернуться в квадрат</small>
            </a>
            {kindHasActionDetails(node.kind) && (
              <button
                type="button"
                role="menuitem"
                onClick={() => selectStep(index, 'action')}
              >
                <b>Детали действия</b>
                <small>
                  {node.kind === 'payment'
                    ? 'Провайдер и тариф'
                    : node.kind === 'code'
                      ? 'Код / доступ'
                      : 'Пауза'}
                </small>
              </button>
            )}
          </div>
        )}
      </div>
    );
  }

  function SquareSender({ index, node }: { index: number; node: NodeRow }) {
    if (!kindNeedsSender(node.kind)) {
      return (
        <div className="constructor-square-sender muted">
          <span className="eyebrow">ИСТОЧНИК</span>
          <span className="fine">Не требуется для этого типа</span>
        </div>
      );
    }

    if (node.kind === 'email') {
      if (!vaultEmail.length) {
        return (
          <div className="constructor-square-sender">
            <span className="eyebrow">FROM</span>
            <VaultEmptyCta onOpenConnections={onOpenConnections} />
          </div>
        );
      }
      return (
        <div className="constructor-square-sender">
          <label>
            <span className="eyebrow">FROM</span>
            <select
              value={String(node.config.from_vault_id || node.config.vault_id || '')}
              onChange={(e) => {
                const vid = e.target.value;
                const row = vaultEmail.find((v) => String(v.id) === vid);
                const addr = row ? String((row.meta as Row)?.from_address || '') : '';
                updateNode(index, {
                  from_address: addr || node.from_address || null,
                  config: {
                    ...node.config,
                    from_vault_id: vid || null,
                    vault_id: vid || null,
                  },
                });
              }}
              onClick={(e) => e.stopPropagation()}
            >
              <option value="">Ящик из подключения…</option>
              {vaultEmail.map((v) => (
                <option key={String(v.id)} value={String(v.id)}>
                  {String(v.label)}
                  {(v.meta as Row)?.from_address
                    ? ` · ${String((v.meta as Row).from_address)}`
                    : ''}
                </option>
              ))}
            </select>
          </label>
        </div>
      );
    }

    if (node.kind === 'telegram') {
      if (!vaultMessaging.length) {
        return (
          <div className="constructor-square-sender">
            <span className="eyebrow">БОТ</span>
            <VaultEmptyCta onOpenConnections={onOpenConnections} />
          </div>
        );
      }
      return (
        <div className="constructor-square-sender">
          <label>
            <span className="eyebrow">БОТ</span>
            <select
              value={String(node.config.vault_id || '')}
              onChange={(e) => {
                const vid = e.target.value;
                updateNode(index, {
                  config: { ...node.config, vault_id: vid || null },
                });
              }}
              onClick={(e) => e.stopPropagation()}
            >
              <option value="">Telegram-бот из подключения…</option>
              {vaultMessaging.map((v) => (
                <option key={String(v.id)} value={String(v.id)}>
                  {String(v.label)} · {String(v.type_label || v.type)}
                </option>
              ))}
            </select>
          </label>
        </div>
      );
    }

    // payment
    if (!vaultPayment.length) {
      return (
        <div className="constructor-square-sender">
          <span className="eyebrow">ОПЛАТА</span>
          <VaultEmptyCta onOpenConnections={onOpenConnections} />
        </div>
      );
    }
    return (
      <div className="constructor-square-sender">
        <label>
          <span className="eyebrow">ОПЛАТА</span>
          <select
            value={String(node.config.vault_id || '')}
            onChange={(e) => {
              const vid = e.target.value;
              const row = vaultPayment.find((v) => String(v.id) === vid);
              const provider = row
                ? String(row.type)
                : String(node.config.provider || 'robokassa');
              updateNode(index, {
                config: {
                  ...node.config,
                  vault_id: vid || null,
                  provider:
                    provider === 'yookassa'
                      ? 'yookassa'
                      : provider === 'robokassa'
                        ? 'robokassa'
                        : node.config.provider,
                },
              });
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <option value="">Платёж из подключения…</option>
            {vaultPayment.map((v) => (
              <option key={String(v.id)} value={String(v.id)}>
                {String(v.label)} · {String(v.type_label || v.type)}
              </option>
            ))}
          </select>
        </label>
      </div>
    );
  }

  return (
    <div className="constructor-layout" id="action-constructor">
      <aside className="constructor-rail panel">
        <div className="panel-title">
          <div>
            <h2>Цепочки</h2>
            <p className="muted">База проекта/ветки · черновики</p>
          </div>
          <button
            type="button"
            className="link"
            onClick={() => {
              setChainId('');
              setRevision(1);
              setName('Новая цепочка');
              setBranchId('');
              setIsBase(false);
              setNodes([]);
              setSelected(null);
              setEditorOpen(false);
              setPlusOpenAt(null);
              setDryResult(null);
            }}
          >
            + Новая
          </button>
        </div>
        {baseChain && (
          <p className="fine constructor-base-hint" data-testid="project-base-chain">
            База проекта: <b>{String(baseChain.name)}</b>
          </p>
        )}
        <ul className="constructor-list">
          {chains.map((c) => (
            <li key={String(c.id)}>
              <button
                type="button"
                className={chainId === c.id ? 'active' : undefined}
                onClick={() => {
                  setChainId(String(c.id));
                  setName(String(c.name));
                  setRevision(Number(c.revision) || 1);
                  setBranchId(c.branch_id ? String(c.branch_id) : '');
                  setIsBase(Boolean(c.is_base));
                  const loaded = Array.isArray(c.nodes) ? (c.nodes as NodeRow[]) : [];
                  setNodes(loaded);
                  setSelected(loaded.length ? 0 : null);
                  setEditorOpen(Boolean(loaded.length));
                  setPlusOpenAt(null);
                  setDryResult(null);
                }}
              >
                {String(c.name)}
                <small>
                  {c.is_base ? 'база · ' : ''}
                  {String(c.state)}
                  {c.branch_id
                    ? ` · ${
                        branches.find((b) => String(b.id) === String(c.branch_id))?.name || 'ветка'
                      }`
                    : ''}
                </small>
              </button>
            </li>
          ))}
          {!chains.length && <li className="muted">Пока нет цепочек — создайте новую.</li>}
        </ul>
      </aside>

      <div className="constructor-stage">
        <section className="panel constructor-canvas">
          <div className="panel-title">
            <div className="constructor-name-block">
              <h2>Холст</h2>
              <label className="constructor-name-field">
                Название цепочки
                <input value={name} onChange={(e) => setName(e.target.value)} />
              </label>
              <label className="constructor-name-field">
                Ветка (опционально)
                <select value={branchId} onChange={(e) => setBranchId(e.target.value)}>
                  <option value="">Весь проект</option>
                  {branches.map((b) => (
                    <option key={String(b.id)} value={String(b.id)}>
                      {String(b.name)}
                    </option>
                  ))}
                </select>
              </label>
              <p className="fine">
                {chainId && isBase
                  ? `Сейчас базовая цепочка ${baseScopeLabel(branchId || null)}`
                  : 'Сохранить сделает эту цепочку базой выбранного проекта/ветки'}
              </p>
            </div>
            <div className="constructor-actions">
              <button type="button" disabled={busy} onClick={() => void saveChain()}>
                Сохранить
              </button>
              <button type="button" disabled={busy} onClick={()=>void validateChain()}>Проверить план</button>
              <button type="button" className="primary" disabled={busy} onClick={() => void publishChain()}>
                Опубликовать
              </button>
            </div>
          </div>

          <p className="fine constructor-hint">
            Сначала соберите цепочку действий — даже если медиатека или каналы пока пусты. Текст, файлы и
            отправители подключаются позже. <b>+</b> справа — тип шага; <b>+</b> сверху — текст / медиатека /
            детали; снизу и справа — ящик / бот из Подключений.{' '}
            <a href={mediaUrl} target="_blank" rel="noopener noreferrer">
              Открыть в Сообщения
            </a>
          </p>

          <div
            className="constructor-flow constructor-flow-squares"
            aria-label="Последовательность шагов"
          >
            <div className="constructor-fixed">
              <strong>Клиент получает</strong>
              <p className="fine">Старт цепочки</p>
            </div>

            <div className="constructor-connector constructor-connector-h">
              <TypeMenu menuKey="flow-start" afterIndex={-1} testId="constructor-plus-start" />
            </div>

            {nodes.map((node, index) => (
              <div key={node.id} className="constructor-step-block">
                <div
                  className={`constructor-square${selected === index ? ' selected' : ''}`}
                  data-step-index={index}
                >
                  <TopMenu index={index} node={node} />
                  <span className="constructor-step-index" aria-hidden="true">
                    {index + 1}
                  </span>
                  <button type="button" className="square-body" onClick={() => selectStep(index)}>
                    <b>{node.title}</b>
                    <small>
                      {nodeKinds.find(k=>k.id===node.kind)?.label||node.kind}
                      {node.media_asset_id ? ` · ${String(node.media_asset_id).slice(0, 8)}…` : ''}
                    </small>
                    {nodeBody(node) ? (
                      <span className="constructor-square-snippet">{nodeBody(node).slice(0, 72)}</span>
                    ) : null}
                  </button>
                  {node.kind==='condition'&&<small className="chain-branches">Да → {nodes.find(n=>n.id===node.config.yes)?.title||'Завершить'}<br/>Нет → {nodes.find(n=>n.id===node.config.no)?.title||'Завершить'}</small>}
                  <SquareSender index={index} node={node} />
                </div>
                <div className="constructor-connector constructor-connector-h">
                  <TypeMenu menuKey={node.id} afterIndex={index} />
                </div>
              </div>
            ))}
          </div>

          {showEmptyGuide && (
            <div className="empty compact constructor-empty-guide" data-testid="constructor-soft-empty">
              <h3>С чего начать</h3>
              <p>
                Нажмите «+» справа от «Клиент получает» — выберите тип (контакт, опрос, письмо, оплата…).
                Пустая медиатека или отсутствие ящика/бота не блокируют цепочку: сначала шаги, потом вложения.
              </p>
              <div className="row constructor-start-ctas-inline">
                <button
                  type="button"
                  className="primary"
                  data-testid="constructor-soft-add-step"
                  onClick={() => setPlusOpenAt((cur) => (cur === 'flow-start' ? null : 'flow-start'))}
                >
                  Добавить шаг
                </button>
                <button type="button" className="link" onClick={openMediaBrowse}>
                  Из медиатеки
                </button>
                {onOpenConnections ? (
                  <button type="button" className="link" onClick={onOpenConnections}>
                    Настроить в Подключениях
                  </button>
                ) : (
                  <a href="#connections">Настроить в Подключениях</a>
                )}
              </div>
            </div>
          )}

          <ChainRuns api={api} pid={pid} cid={chainId} revision={revision} connections={meta?.delivery_connections||[]} onBusy={onBusy} onNotice={onNotice} busy={busy}/>
          <div className="constructor-dryrun">
            <h3>Тестовая отправка</h3>
            <p className="fine">
              Сообщение действительно отправится на указанный адрес.
            </p>
            <label>
              Email
              <input
                value={dryEmail}
                onChange={(e) => {
                  setDryEmail(e.target.value);
                  setDryResult(null);
                }}
                placeholder="you@example.ru"
              />
            </label>
            <label>
              Telegram
              <input
                value={dryTg}
                onChange={(e) => {
                  setDryTg(e.target.value);
                  setDryResult(null);
                }}
                placeholder="@username или chat_id"
              />
            </label>
            <button type="button" disabled={busy} onClick={() => void dryRun()}>
              Отправить тестовое сообщение
            </button>
            {dryResult ? (
              <div
                className={`constructor-dryrun-status ${
                  dryResult.ok ? 'is-ok' : String(dryResult.status) === 'partial' ? 'is-partial' : 'is-fail'
                }`}
                role="status"
                aria-live="polite"
              >
                <b>
                  {dryResult.ok
                    ? 'Принято сервисом'
                    : String(dryResult.status) === 'partial'
                      ? 'Частично'
                      : 'Не доставлено'}
                </b>
                <p>{String(dryResult.status_message || '')}</p>
                <ul>
                  {(((dryResult.report as Row | undefined)?.steps as Row[] | undefined) || []).flatMap((step) =>
                    ((step.deliveries as Row[] | undefined) || [])
                      .filter((d) => d.channel === 'email' || d.channel === 'telegram')
                      .map((d, i) => (
                        <li key={`${String(step.id)}-${String(d.channel)}-${i}`} className={d.ok ? 'ok' : 'fail'}>
                          <span>{String(d.channel)}</span>
                          {String(d.message || d.reason || (d.ok ? 'ok' : 'ошибка'))}
                        </li>
                      )),
                  )}
                </ul>
              </div>
            ) : null}
          </div>
        </section>

        <aside className="constructor-side" aria-label="Превью и редактор шага">
          <section className="panel constructor-preview" aria-label="Превью шага">
            <div className="panel-title">
              <h2>Превью</h2>
              {current ? <span className="badge">{current.kind}</span> : null}
            </div>
            {!current ? (
              <p className="fine">Выберите шаг на холсте — здесь появится текст и канал.</p>
            ) : (
              <>
                <p className="constructor-preview-channel">
                  <span className="eyebrow">КАНАЛ</span>
                  {previewChannel}
                </p>
                <div className="constructor-preview-frame" data-kind={current.kind}>
                  <header>
                    <b>{current.title || 'Без названия'}</b>
                    <small>
                      шаг {(selected ?? 0) + 1} из {nodes.length}
                      {current.config.wait_minutes
                        ? ` · пауза ${String(current.config.wait_minutes)} мин`
                        : ''}
                    </small>
                  </header>
                  <div className="constructor-preview-body">
                    {previewBody ? (
                      <pre>{previewBody}</pre>
                    ) : current.media_asset_id ? (
                      <p className="fine">
                        Тело из asset медиатеки <code>{String(current.media_asset_id).slice(0, 8)}…</code>.
                        Допишите текст в панели справа или оставьте asset как есть.
                      </p>
                    ) : (
                      <p className="fine">Нет текста — откройте «+» сверху → Текст / детали.</p>
                    )}
                  </div>
                </div>
                {nodes.length > 1 && (
                  <ol className="constructor-preview-chain fine" aria-label="Цепочка">
                    {nodes.map((n, i) => (
                      <li key={n.id} className={i === selected ? 'is-current' : undefined}>
                        {i + 1}. {n.title || n.kind}
                      </li>
                    ))}
                  </ol>
                )}
              </>
            )}

            {/* Soft protocol: vault channels for pick/sender — never CMS cart. */}
            <div className="constructor-channels" data-testid="constructor-vault-channels">
              <h3>Каналы из Подключений</h3>
              <p className="fine">
                Ящики и Telegram-боты из Connection подключения. Пустой список не блокирует цепочку — выберите
                отправителя на квадрате позже.
              </p>
              {!vaultEmail.length && !vaultMessaging.length ? (
                <VaultEmptyCta onOpenConnections={onOpenConnections} />
              ) : (
                <ul>
                  {vaultEmail.map((v) => (
                    <li key={`em-${String(v.id)}`}>
                      <span className="channel-kind">Email</span>{' '}
                      <b>{String(v.label)}</b>
                      {(v.meta as Row)?.from_address
                        ? ` · ${String((v.meta as Row).from_address)}`
                        : ''}
                    </li>
                  ))}
                  {vaultMessaging.map((v) => (
                    <li key={`tg-${String(v.id)}`}>
                      <span className="channel-kind">Telegram</span>{' '}
                      <b>{String(v.label)}</b>
                      {v.type_label || v.type ? ` · ${String(v.type_label || v.type)}` : ''}
                    </li>
                  ))}
                </ul>
              )}
              {onOpenConnections ? (
                <p className="fine">
                  <button type="button" className="link" onClick={onOpenConnections}>
                    Открыть Подключения
                  </button>
                </p>
              ) : (
                <p className="fine">
                  <a href="#connections">Открыть Подключения</a>
                </p>
              )}
            </div>
          </section>

          <div
            className={`constructor-editor-drawer${editorOpen && current ? ' is-open' : ''}`}
            role="dialog"
            aria-modal="false"
            aria-label="Редактор шага"
            hidden={!(editorOpen && current)}
          >
            {current && selected !== null && (
              <div className="panel constructor-editor">
                <div className="panel-title">
                  <div>
                    <h2>Шаг {(selected ?? 0) + 1}</h2>
                    <p className="muted">
                      {(meta?.kinds||[]).find((k:Row)=>k.value===current.kind)?.label||({email:'Письмо',telegram:'Telegram',survey:'Вопрос',wait:'Пауза',condition:'Условие',operator_pause:'Решение сотрудника',finish:'Завершение'} as Record<string,string>)[current.kind]||'Действие'}
                      {editorFocus === 'action' ? ' · детали действия' : ''}
                    </p>
                  </div>
                  <button
                    type="button"
                    className="link"
                    aria-label="Закрыть редактор"
                    onClick={() => setEditorOpen(false)}
                  >
                    Свернуть
                  </button>
                </div>

                <label>
                  Заголовок
                  <input
                    value={current.title}
                    onChange={(e) => updateNode(selected, { title: e.target.value })}
                  />
                </label>

                {['email','telegram'].includes(current.kind)&&<label>Подключение для доставки<select value={String(current.config.connection_id||'')} onChange={e=>updateNode(selected,{config:{...current.config,connection_id:e.target.value||undefined}})}><option value="">Подключение запуска</option>{((meta?.delivery_connections||[]) as Row[]).filter(c=>c.active&&c.platform===current.kind&&c.role!=='channel').map(c=><option key={c.id} value={c.id}>{c.name}</option>)}</select></label>}
                {current.kind==='survey'&&<><label>Имя ответа для условий<input value={String(current.config.key||'q_'+current.id)} onChange={e=>updateNode(selected,{config:{...current.config,key:e.target.value}})}/></label><label>Вопрос<textarea rows={3} value={String(current.config.question||current.config.body||current.title)} onChange={e=>updateNode(selected,{config:{...current.config,question:e.target.value}})}/></label><label>Варианты ответа, по одному на строке<textarea rows={4} value={Array.isArray(current.config.options)?current.config.options.join('\n'):'Да\nНет'} onChange={e=>updateNode(selected,{config:{...current.config,options:e.target.value.split('\n')}})}/></label></>}
                {current.kind==='condition'&&<><label>Ответ на вопрос<select value={String(current.config.key||'')} onChange={e=>updateNode(selected,{config:{...current.config,key:e.target.value}})}><option value="">Выберите вопрос</option>{nodes.filter(n=>n.kind==='survey').map(n=><option key={n.id} value={String(n.config.key||'q_'+n.id)}>{n.title}</option>)}</select></label><label>Ответ равен<input value={String(current.config.equals??'')} onChange={e=>updateNode(selected,{config:{...current.config,equals:e.target.value}})}/></label>{['yes','no'].map(branch=><label key={branch}>{branch==='yes'?'Если да':'Если нет'}<select value={String(current.config[branch]||'')} onChange={e=>updateNode(selected,{config:{...current.config,[branch]:e.target.value}})}><option value="">Выберите шаг</option>{nodes.filter(n=>n.id!==current.id).map(n=><option key={n.id} value={n.id}>{n.title}</option>)}<option value="finish">Завершить</option></select></label>)}</>}
                {!['finish','condition'].includes(current.kind)&&<label>Следующий шаг<select value={String(current.config.next||'')} onChange={e=>updateNode(selected,{config:{...current.config,next:e.target.value||undefined}})}><option value="">Следующий на холсте</option>{nodes.filter(n=>n.id!==current.id).map(n=><option key={n.id} value={n.id}>{n.title}</option>)}<option value="finish">Завершить</option></select></label>}
                {['payment','code'].includes(current.kind)&&<label>{current.kind==='payment'?'Ссылка на оплату':'Ссылка на доступ'}<input type="url" value={String(current.config.url||'')} onChange={e=>updateNode(selected,{config:{...current.config,url:e.target.value}})} placeholder="https://"/></label>}
                {current.kind==='wait'&&<label className="row"><input type="checkbox" checked={!!current.config.cancel_on_reply} onChange={e=>updateNode(selected,{config:{...current.config,cancel_on_reply:e.target.checked}})}/>Прервать паузу при ответе человека</label>}
                {(editorFocus === 'message' || !kindHasActionDetails(current.kind)) && (
                  <label>
                    Сообщение
                    <textarea
                      rows={6}
                      value={previewBody}
                      onChange={(e) =>
                        updateNode(selected, {
                          config: { ...current.config, body: e.target.value, text: e.target.value },
                        })
                      }
                      placeholder="Текст сообщения без тяжёлой загрузки файлов…"
                    />
                  </label>
                )}

                {/* Pause: always for wait; otherwise when editing message / kinds without action pane */}
                {(current.kind === 'wait' ||
                  editorFocus === 'message' ||
                  !kindHasActionDetails(current.kind)) && (
                  <label>
                    {current.kind === 'wait' ? 'Пауза (мин)' : 'Пауза перед шагом (мин)'}
                    <input
                      type="number"
                      min={0}
                      value={String(current.config.wait_minutes ?? '')}
                      onChange={(e) => {
                        const raw = e.target.value;
                        const wait = raw === '' ? undefined : Number(raw);
                        updateNode(selected, {
                          config: {
                            ...current.config,
                            wait_minutes: wait === undefined || Number.isNaN(wait) ? undefined : wait,
                          },
                        });
                      }}
                      placeholder={current.kind === 'wait' ? 'например 60' : '0'}
                    />
                  </label>
                )}

                {(editorFocus === 'action' || current.kind === 'payment') && current.kind === 'payment' && (
                  <>
                    <label>
                      Провайдер
                      <select
                        value={String(current.config.provider || 'robokassa')}
                        onChange={(e) =>
                          updateNode(selected, {
                            config: { ...current.config, provider: e.target.value },
                          })
                        }
                      >
                        {(paymentProviders.length
                          ? paymentProviders
                          : [
                              { id: 'robokassa', label: 'Robokassa' },
                              { id: 'yookassa', label: 'ЮKassa' },
                            ]
                        ).map((p) => (
                          <option key={String(p.id)} value={String(p.id)}>
                            {String(p.label || p.id)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Тариф
                      <select
                        value={String(current.config.tariff_mode || 'fixed')}
                        onChange={(e) =>
                          updateNode(selected, {
                            config: { ...current.config, tariff_mode: e.target.value },
                          })
                        }
                      >
                        {(tariffModes.length
                          ? tariffModes
                          : [
                              { id: 'fixed', label: 'Фиксированный тариф' },
                              { id: 'open', label: 'Открытая сумма' },
                            ]
                        ).map((t) => (
                          <option key={String(t.id)} value={String(t.id)}>
                            {String(t.label || t.id)}
                          </option>
                        ))}
                      </select>
                    </label>
                    {String(current.config.tariff_mode || 'fixed') === 'fixed' && (
                      <label>
                        Сумма (коп.)
                        <input
                          type="number"
                          min={0}
                          value={String(current.config.amount_minor ?? '')}
                          onChange={(e) => {
                            const raw = e.target.value;
                            const amount = raw === '' ? undefined : Number(raw);
                            updateNode(selected, {
                              config: {
                                ...current.config,
                                amount_minor:
                                  amount === undefined || Number.isNaN(amount) ? undefined : amount,
                              },
                            });
                          }}
                          placeholder="например 50000"
                        />
                      </label>
                    )}
                  </>
                )}

                {(editorFocus === 'action' || current.kind === 'code') && current.kind === 'code' && (
                  <label>
                    Код / доступ
                    <input
                      value={String(current.config.access_code || '')}
                      onChange={(e) =>
                        updateNode(selected, {
                          config: { ...current.config, access_code: e.target.value },
                        })
                      }
                      placeholder="Код или ссылка доступа"
                    />
                  </label>
                )}

                {current.kind === 'email' && (
                  <>
                    {vaultEmail.length ? (
                      <label>
                        Подключение (From)
                        <select
                          value={String(current.config.from_vault_id || current.config.vault_id || '')}
                          onChange={(e) => {
                            const vid = e.target.value;
                            const row = vaultEmail.find((v) => String(v.id) === vid);
                            const addr = row ? String((row.meta as Row)?.from_address || '') : '';
                            updateNode(selected, {
                              from_address: addr || current.from_address || null,
                              config: {
                                ...current.config,
                                from_vault_id: vid || null,
                                vault_id: vid || null,
                              },
                            });
                          }}
                        >
                          <option value="">Выбрать подключение…</option>
                          {vaultEmail.map((v) => (
                            <option key={String(v.id)} value={String(v.id)}>
                              {String(v.label)}
                              {(v.meta as Row)?.from_address
                                ? ` · ${String((v.meta as Row).from_address)}`
                                : ''}
                            </option>
                          ))}
                        </select>
                      </label>
                    ) : (
                      <VaultEmptyCta onOpenConnections={onOpenConnections} />
                    )}
                  </>
                )}

                {current.kind === 'telegram' && (
                  <>
                    {vaultMessaging.length ? (
                      <label>
                        Бот / канал
                        <select
                          value={String(current.config.vault_id || '')}
                          onChange={(e) => {
                            const vid = e.target.value;
                            updateNode(selected, {
                              config: { ...current.config, vault_id: vid || null },
                            });
                          }}
                        >
                          <option value="">Выбрать подключение…</option>
                          {vaultMessaging.map((v) => (
                            <option key={String(v.id)} value={String(v.id)}>
                              {String(v.label)} · {String(v.type_label || v.type)}
                            </option>
                          ))}
                        </select>
                      </label>
                    ) : (
                      <VaultEmptyCta onOpenConnections={onOpenConnections} />
                    )}
                    {vaultMessaging.length > 0 && onOpenConnections && (
                      <p className="fine">
                        приём событий бота:{' '}
                        <button type="button" className="link" onClick={onOpenConnections}>
                          Activate в Подключениях
                        </button>
                      </p>
                    )}
                  </>
                )}

                {current.kind === 'payment' && (
                  <>
                    {vaultPayment.length ? (
                      <label>
                        Платёжное подключение
                        <select
                          value={String(current.config.vault_id || '')}
                          onChange={(e) => {
                            const vid = e.target.value;
                            const row = vaultPayment.find((v) => String(v.id) === vid);
                            const provider = row
                              ? String(row.type)
                              : String(current.config.provider || 'robokassa');
                            updateNode(selected, {
                              config: {
                                ...current.config,
                                vault_id: vid || null,
                                provider:
                                  provider === 'yookassa'
                                    ? 'yookassa'
                                    : provider === 'robokassa'
                                      ? 'robokassa'
                                      : current.config.provider,
                              },
                            });
                          }}
                        >
                          <option value="">Выбрать подключение…</option>
                          {vaultPayment.map((v) => (
                            <option key={String(v.id)} value={String(v.id)}>
                              {String(v.label)} · {String(v.type_label || v.type)}
                            </option>
                          ))}
                        </select>
                      </label>
                    ) : (
                      <VaultEmptyCta onOpenConnections={onOpenConnections} />
                    )}
                  </>
                )}

                {needsChannel ? null : (
                  <p className="fine">Текст — в поле «Сообщение»; файлы — из медиатеки (Клиенты и продажи или Сообщения Единый вход).</p>
                )}

                {current?.media_asset_id ? (
                  <p className="fine" data-testid="square-media-asset">
                    Медиа: <code>{String(current.media_asset_id).slice(0, 12)}…</code>
                    {current.config?.media_content_kind || current.config?.content_kind
                      ? ` · ${String(current.config.media_content_kind || current.config.content_kind)}`
                      : ''}
                  </p>
                ) : null}

                <div className="row constructor-editor-actions">
                  <button type="button" className="link danger-text" onClick={() => removeNode(selected)}>
                    Удалить шаг
                  </button>
                  <button type="button" onClick={() => current && openMediaOverlay(current.id)}>
                    Из медиатеки
                  </button>
                  <a
                    className="link"
                    href={mediaUrl}
                    onClick={(e) => {
                      e.preventDefault();
                      if (current) openSignalMedia(current.id);
                    }}
                  >
                    Открыть в Сообщения
                  </a>
                </div>
              </div>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
