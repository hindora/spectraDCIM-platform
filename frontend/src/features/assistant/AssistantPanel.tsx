import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import {
  ApiError, api, atLeast, type AnomalyIncidentDetail, type AssistantAnswer,
  type AssistantConversation, type AssistantMessage, type AssistantProposal, type LlmStatus,
} from '../../api/client';
import { Notice } from '../../components/Notice';
import { humanise } from '../../lib/format';
import './assistant.css';

/** The assistant, in the incident page's rail (docs/41 section 13.2).
 *
 *  An operator asks about the incident in front of them. The answer comes
 *  from this incident's data and names its sources: every bracketed id in
 *  it is a thing the reader can see, and most can be opened. What the model
 *  could not confirm sits apart, under its own label.
 *
 *  It reads. Nothing here acknowledges, shelves, tickets or switches
 *  anything; the page's own buttons do that.
 *
 *  The answer arrives whole, not word by word. A model takes ten to twenty
 *  seconds, so the wait says what is happening and how long it has been. */

type Enabled = Extract<LlmStatus, { enabled: true }>;

/** One or more ids in square brackets: `[C1]`, `[M-c1e62a00, G3]`. The same
 *  shapes the server's checker accepts, so nothing it passed is left as text. */
const ID = '(?:DATA|I|[A-Z]{1,2}\\d{1,3}|[A-Z]-[A-Za-z0-9_.:-]{2,80})';
const CITATION = new RegExp(`\\[\\s*(${ID}(?:\\s*[,;]\\s*${ID})*)\\s*\\]`, 'g');

const UNCONFIRMED = /\n?\s*Not confirmed:\s*/;

type Source = { id: string; label: string; open?: () => void };

function errText(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  return 'The request did not reach the server. Check the connection and try again.';
}
const errCode = (e: unknown) => (e instanceof ApiError ? (e.detail?.code as string | undefined) : undefined);

/** A stored time, in the reader's own zone, as the rest of the page shows it. */
const clock = (iso: string | null | undefined) => (iso
  ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false }) : '');
/** A time the summary wrote: already in the reader's zone, so read as written. */
const written = (iso: string | null | undefined) => (iso ? iso.slice(11, 16) : '');

export function AssistantPanel({ inc, status, onAlarm }: {
  inc: AnomalyIncidentDetail; status: Enabled; onAlarm: (id: string) => void;
}) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const open = inc.state === 'open';

  const convQ = useQuery<AssistantConversation>({
    queryKey: ['assistant-conversation', inc.id],
    queryFn: () => api.assistantConversation(inc.id),
    retry: false, staleTime: Infinity,
  });
  // What the model is shown, read for the names behind the ids it cites.
  const summaryQ = useQuery({
    queryKey: ['assistant-summary', inc.id],
    queryFn: () => api.assistantSummary(inc.id),
    retry: false, staleTime: 60_000,
  });

  const conv = convQ.data;
  const [draft, setDraft] = useState('');
  /** The question being answered, shown at once, before the answer exists. */
  const [asking, setAsking] = useState<string | null>(null);
  const [since, setSince] = useState(0);
  /** An answer that was not stored (the model could not be reached). */
  const [unsaved, setUnsaved] = useState<{ question: string; answer: AssistantAnswer } | null>(null);

  const ask = useMutation({
    mutationFn: (text: string) => api.assistantAsk(conv!.id, text),
    onMutate: (text) => { setAsking(text); setSince(Date.now()); setUnsaved(null); },
    onSuccess: (answer, text) => {
      if (answer.id == null) setUnsaved({ question: text, answer });
      void qc.invalidateQueries({ queryKey: ['assistant-conversation', inc.id] });
    },
    onSettled: () => setAsking(null),
  });
  const restart = useMutation({
    mutationFn: () => api.assistantConversation(inc.id, true),
    onSuccess: (fresh) => {
      qc.setQueryData(['assistant-conversation', inc.id], fresh);
      setUnsaved(null); ask.reset();
    },
  });

  // Seconds waited, ticking while a question is out.
  const [, tick] = useState(0);
  useEffect(() => {
    if (!asking) return;
    const t = window.setInterval(() => tick((n) => n + 1), 1000);
    return () => window.clearInterval(t);
  }, [asking]);
  const waited = asking ? Math.max(0, Math.round((Date.now() - since) / 1000)) : 0;

  // Keep the newest message in view.
  const end = useRef<HTMLDivElement>(null);
  const count = (conv?.messages.length ?? 0) + (asking ? 1 : 0) + (unsaved ? 1 : 0);
  useEffect(() => { end.current?.scrollIntoView({ block: 'nearest' }); }, [count, waited > 0]);

  const sources = useSources(inc, summaryQ.data?.summary, onAlarm, navigate);

  const full = !!conv && (conv.full || conv.closed);
  const submit = (text: string) => {
    const q = text.trim();
    if (!q || !conv || asking || full) return;
    setDraft('');
    ask.mutate(q);
  };

  const suggestions = open
    ? ['Why was this incident created?', 'What is affected right now?',
       'What should I do first?', 'Summarise this for shift handover.']
    : ['Why was this incident created?', 'What was affected?',
       'What ended it?', 'Summarise this for shift handover.'];
  const empty = !!conv && conv.messages.length === 0 && !asking && !unsaved;

  return (
    <aside className="dv-card ip-rail as-panel" aria-label="Assistant">
      <h3>Assistant
        {conv && conv.messages.length > 0 && (
          <button type="button" className="linklike as-restart" disabled={restart.isPending || !!asking}
                  onClick={() => restart.mutate()}>
            Start over
          </button>
        )}
      </h3>
      <p className="as-about">
        Ask about this incident. Answers come from this incident’s data and name their sources.
        {' '}Model: <span className="mono">{status.model}</span>.{' '}
        {status.leaves_site
          ? `Your questions and this incident’s data are sent to ${status.recipient}.`
          : 'Nothing is sent outside your network.'}
      </p>

      {convQ.isLoading && <p className="dv-empty">Opening the conversation…</p>}
      {convQ.error && <Notice tone="error">{errText(convQ.error)}</Notice>}

      {conv && (
        <div className="as-thread" role="log" aria-live="polite" aria-label="Conversation">
          {conv.messages.map((m) => (m.role === 'user'
            ? <Question key={m.id} text={m.text} at={m.created_at} />
            : <Answer key={m.id} m={m} sources={sources} open={open} incidentId={inc.id} />))}
          {unsaved && (
            <>
              <Question text={unsaved.question} />
              <div className="as-answer is-unavailable">
                <p>{unsaved.answer.text}</p>
                {unsaved.answer.reason && <p className="as-foot">{unsaved.answer.reason}</p>}
                <button type="button" onClick={() => submit(unsaved.question)}>Try again</button>
              </div>
            </>
          )}
          {asking && (
            <>
              <Question text={asking} />
              <div className="as-answer is-pending" role="status">
                <span className="as-working">
                  {waited < 4 ? 'Reading the incident…' : 'Asking the model…'}
                </span>
                <span className="as-foot">
                  {waited}s{waited >= 8 ? ' · an answer can take up to 20 seconds' : ''}
                </span>
              </div>
            </>
          )}
          <div ref={end} />
        </div>
      )}

      {empty && (
        <div className="as-suggest">
          {suggestions.map((s) => (
            <button key={s} type="button" onClick={() => submit(s)}>{s}</button>
          ))}
        </div>
      )}

      {ask.error && !asking && (
        errCode(ask.error) === 'conversation_full'
          ? null
          : <Notice tone={ask.error instanceof ApiError && ask.error.status === 429 ? 'warn' : 'error'}
                    className="notice-compact">{errText(ask.error)}</Notice>
      )}
      {(full || errCode(ask.error) === 'conversation_full') && (
        <Notice tone="info" className="notice-compact"
                action={<button type="button" disabled={restart.isPending} onClick={() => restart.mutate()}>
                  Start a new conversation</button>}>
          This conversation is full.
        </Notice>
      )}

      {conv && !full && (
        <form className="as-ask" onSubmit={(e) => { e.preventDefault(); submit(draft); }}>
          <textarea value={draft} rows={1} maxLength={2000} disabled={!!asking}
                    aria-label="Ask about this incident" placeholder="Ask about this incident…"
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(draft); }
                    }} />
          <button type="submit" className="primary" disabled={!draft.trim() || !!asking}>
            {asking ? 'Asking…' : 'Ask'}
          </button>
        </form>
      )}
      {conv && conv.questions > 0 && !full && (
        <p className="as-foot as-count">{conv.questions} of {conv.max_questions} questions in this conversation.</p>
      )}
    </aside>
  );
}

function Question({ text, at }: { text: string; at?: string }) {
  return (
    <div className="as-question">
      <span className="sr-only">You asked: </span>{text}
      {at && <span className="as-foot"> · {clock(at)}</span>}
    </div>
  );
}

const STATUS_NOTE: Record<string, string> = {
  rejected: 'The model’s answer cited things it was not given, so it was not shown.',
  declined: 'The model declined to answer.',
  too_long: 'The answer was cut off before it finished.',
  gave_up: 'The model kept looking things up and did not reach an answer.',
};

function Answer({ m, sources: named, open, incidentId }: {
  m: AssistantMessage; sources: (id: string) => Source; open: boolean; incidentId: string;
}) {
  // A proposal's id names the card under this answer.
  const sources = (id: string): Source => {
    const card = id.startsWith('P-') ? (m.proposals ?? []).find((p) => p.ref === id) : undefined;
    return card ? { id, label: `Suggested: ${card.label}` } : named(id);
  };
  const [showSources, setShowSources] = useState(false);
  const [helpful, setHelpful] = useState<boolean | null>(m.helpful);
  const vote = useMutation({
    mutationFn: (v: boolean) => api.assistantFeedback(m.id, v),
    onMutate: (v) => setHelpful(v),
    onError: () => setHelpful(m.helpful),
  });
  const answered = m.status === 'answered';
  const [confirmed, unconfirmed] = splitUnconfirmed(m.text);
  const cited = (m.cited ?? []).map(sources);
  const lookups = m.lookups.filter((l) => l.ok).length;

  return (
    <div className={`as-answer${answered ? '' : ' is-refused'}`}>
      <span className="sr-only">The assistant answered: </span>
      <Body text={confirmed} sources={sources} />
      {unconfirmed && (
        <div className="as-unconfirmed">
          <span className="as-label">Not confirmed</span>
          <Body text={unconfirmed} sources={sources} />
        </div>
      )}
      {(m.proposals ?? []).map((card) => (
        <ProposalCard key={card.id} card={card} incidentId={incidentId} />
      ))}
      {!answered && m.status && STATUS_NOTE[m.status] && (
        <p className="as-foot">{STATUS_NOTE[m.status]} Try rewording, or use the tabs below the page.</p>
      )}
      {answered && (
        <div className="as-meta">
          <span className="as-foot">
            {clock(m.created_at)}
            {open && m.data_age_s != null ? ` · readings ${age(m.data_age_s)} old` : ''}
            {lookups > 0 ? ` · ${lookups} ${lookups === 1 ? 'lookup' : 'lookups'}` : ''}
            {/* Whose seconds they were, for whoever runs the system. */}
            {atLeast('admin') && m.model_ms != null
              ? ` · model ${(m.model_ms / 1000).toFixed(1)} s of ${((m.total_ms ?? m.model_ms) / 1000).toFixed(1)} s`
                + (m.tokens_in != null ? ` · ${(m.tokens_in + (m.tokens_out ?? 0)).toLocaleString()} tokens` : '')
              : ''}
          </span>
          {cited.length > 0 && (
            <button type="button" className="linklike" aria-expanded={showSources}
                    onClick={() => setShowSources((v) => !v)}>
              {cited.length} {cited.length === 1 ? 'source' : 'sources'}
            </button>
          )}
          <span className="as-votes">
            <button type="button" className={`linklike${helpful === true ? ' is-on' : ''}`}
                    aria-pressed={helpful === true} onClick={() => vote.mutate(true)}>Helpful</button>
            <button type="button" className={`linklike${helpful === false ? ' is-on' : ''}`}
                    aria-pressed={helpful === false} onClick={() => vote.mutate(false)}>Not helpful</button>
          </span>
        </div>
      )}
      {showSources && (
        <ul className="as-sources">
          {cited.map((s) => (
            <li key={s.id}>
              <span className="as-id">{s.id}</span>
              {s.open
                ? <button type="button" className="linklike" onClick={s.open}>{s.label}</button>
                : <span>{s.label}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** What a card says once it is no longer waiting. */
function outcome(card: AssistantProposal): string {
  const key = typeof card.result?.issue_key === 'string' ? card.result.issue_key : null;
  switch (card.state) {
    case 'in_progress': return 'Working…';
    case 'succeeded':
      return card.kind === 'acknowledge' ? 'Acknowledged.'
        : card.kind === 'create_ticket' ? (key ? `Ticket ${key} is already open for this alarm.` : 'Ticket created.')
          : 'Closing note saved.';
    case 'requested':
      return card.kind === 'device_action'
        ? 'Sent to the collector that owns this device.'
        : 'Ticket requested. Its number appears on the alarm once the ticket exists.';
    case 'failed': return `Not done. ${card.detail ?? 'It was refused.'}`;
    case 'dismissed': return 'Dismissed.';
    case 'expired': return 'This suggestion expired. Ask again if you still want it.';
    default: return '';
  }
}

/** An action the assistant put in front of the reader (docs/41 13.3).
 *
 *  It is the page's own action area, not chat text: it says exactly what
 *  will happen, its button names the action, and nothing happens until the
 *  button is pressed. Confirming runs the same handler the page's own
 *  button runs, as the person who pressed it. */
function ProposalCard({ card: given, incidentId }: { card: AssistantProposal; incidentId: string }) {
  const qc = useQueryClient();
  const [card, setCard] = useState(given);
  useEffect(() => setCard(given), [given]);
  const [note, setNote] = useState(given.note ?? '');
  const [, tick] = useState(0);
  const waiting = card.state === 'proposed';
  useEffect(() => {
    if (!waiting) return;
    const t = window.setInterval(() => tick((n) => n + 1), 1000);
    return () => window.clearInterval(t);
  }, [waiting]);
  const left = Math.round((new Date(card.expires_at).getTime() - Date.now()) / 1000);
  const expired = waiting && left <= 0;

  const settle = (next: AssistantProposal) => {
    setCard(next);
    // What it changed is on the page behind the conversation.
    void qc.invalidateQueries({ queryKey: ['assistant-conversation', incidentId] });
    void qc.invalidateQueries({ queryKey: ['anomaly-incident', incidentId] });
    void qc.invalidateQueries({ queryKey: ['alarm'] });
    void qc.invalidateQueries({ queryKey: ['alarm-ticket'] });
  };
  // An equipment action: what it takes down is asked of the platform now,
  // not remembered from when the card was made; and the reader types the
  // device's name, exactly as on the device's own page.
  const equipment = card.kind === 'device_action' && !!card.device_id && !!card.action;
  const [typed, setTyped] = useState('');
  const preview = useQuery({
    queryKey: ['assistant-action-preview', card.id],
    queryFn: () => api.previewAction(card.device_id!, { action: card.action!, outlet: card.outlet }),
    enabled: equipment && waiting, staleTime: 30_000, retry: false,
  });
  const commandId = typeof card.result?.command_id === 'string' ? card.result.command_id : null;
  const command = useQuery({
    queryKey: ['assistant-action-status', card.id],
    queryFn: () => api.actionStatus(card.device_id!, commandId!),
    enabled: equipment && card.state === 'requested' && !!commandId,
    refetchInterval: (q) => {
      const s = q.state.data?.state;
      return s === undefined || s === 'pending' || s === 'delivered' ? 2000 : false;
    },
  });
  const nameOk = !equipment || !card.needs_name
    || typed.trim() === (preview.data?.confirm_name ?? card.device_name ?? '');
  const confirm = useMutation({
    mutationFn: () => api.assistantConfirm(card.id,
      card.kind === 'closing_note' ? { note }
        : equipment ? { device_name: typed.trim() || undefined } : {}),
    onSuccess: (r) => settle(r.proposal),
  });
  const dismiss = useMutation({
    mutationFn: () => api.assistantDismiss(card.id),
    onSuccess: (r) => settle(r.proposal),
  });
  const busy = confirm.isPending || dismiss.isPending;
  const state = expired ? 'expired' : card.state;
  const shownCard = { ...card, state } as AssistantProposal;
  const tone = state === 'failed' ? ' is-failed' : state === 'succeeded' || state === 'requested' ? ' is-done' : '';

  return (
    <div className={`as-card${tone}`} role="group" aria-label={`Suggested action: ${card.label}`}>
      <span className="as-label">Suggested action</span>
      <p className="as-card-what">{card.label}</p>
      {card.kind === 'closing_note' && (state === 'proposed' ? (
        <textarea className="as-card-note" value={note} rows={4} maxLength={2000} disabled={busy}
                  aria-label="Closing note" onChange={(e) => setNote(e.target.value)} />
      ) : (card.note && <p className="as-card-quote">{card.note}</p>))}
      {equipment && state === 'proposed' && (
        <div className="as-card-impact">
          {card.effect && <p>{card.effect}</p>}
          {preview.isPending && <p className="muted">Checking what this takes down…</p>}
          {preview.error && (
            <p className="as-card-outcome is-error" role="alert">
              Could not check what this takes down: {errText(preview.error)}
            </p>
          )}
          {preview.data && (
            <>
              {preview.data.dark.length > 0 && (
                <p><b>Goes dark:</b> {preview.data.dark.map((d) => `${d.name} (${d.why})`).join('; ')}</p>
              )}
              {preview.data.degraded.length > 0 && (
                <p><b>Loses redundancy:</b> {preview.data.degraded.map((d) => `${d.name} (${d.why})`).join('; ')}</p>
              )}
              {preview.data.note && <p>{preview.data.note}</p>}
              {!preview.data.allowed && (
                <p className="as-card-outcome is-error">This needs {preview.data.needs_role} access.</p>
              )}
            </>
          )}
          {card.needs_name && (
            <label className="as-card-name">
              Type <b>{preview.data?.confirm_name ?? card.device_name}</b> to confirm
              <input type="text" value={typed} disabled={busy} autoComplete="off" spellCheck={false}
                     onChange={(e) => setTyped(e.target.value)} />
            </label>
          )}
        </div>
      )}
      {equipment && card.state === 'requested' && (
        <p className="as-card-outcome" role="status">
          {command.data?.state === 'succeeded' ? `Done. ${command.data.detail ?? ''}`
            : command.data?.state === 'failed' ? `The device refused it. ${command.data.detail ?? ''}`
              : command.data?.state === 'expired' || command.data?.state === 'cancelled'
                ? 'It did not reach the device in time.'
                : 'Waiting for the device…'}
          {' '}<Link to={`/devices/${card.device_id}`}>Open the device</Link>
        </p>
      )}
      {state === 'proposed' ? (
        <div className="as-card-row">
          <button type="button" className="primary" disabled={busy || (card.kind === 'closing_note' && note.trim().length < 3)
                    || !nameOk || (equipment && (!preview.data || !preview.data.allowed))}
                  onClick={() => confirm.mutate()}>
            {confirm.isPending ? 'Working…' : card.button}
          </button>
          <button type="button" disabled={busy} onClick={() => dismiss.mutate()}>Dismiss</button>
          <span className="as-foot">
            expires in {Math.floor(left / 60)}:{String(left % 60).padStart(2, '0')}
          </span>
        </div>
      ) : !(equipment && card.state === 'requested') && (
        <p className="as-card-outcome" role="status">{outcome(shownCard)}</p>
      )}
      {(confirm.error || dismiss.error) && (
        <p className="as-card-outcome is-error" role="alert">{errText(confirm.error ?? dismiss.error)}</p>
      )}
    </div>
  );
}

const age = (s: number) => (s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`);

function splitUnconfirmed(text: string): [string, string | null] {
  const at = text.search(UNCONFIRMED);
  if (at < 0) return [text, null];
  return [text.slice(0, at).trimEnd(), text.slice(at).replace(UNCONFIRMED, '').trim() || null];
}

/** An answer's text with each citation as a small button: hover names the
 *  source, and one that can be opened opens. */
function Body({ text, sources }: { text: string; sources: (id: string) => Source }) {
  const parts: React.ReactNode[] = [];
  let last = 0;
  let n = 0;
  for (const match of text.matchAll(CITATION)) {
    const at = match.index ?? 0;
    if (at > last) parts.push(text.slice(last, at));
    for (const id of match[1].split(/[,;]/).map((s) => s.trim())) {
      const s = sources(id);
      parts.push(
        <button key={`c${n++}`} type="button" className={`as-src${s.open ? ' is-link' : ''}`}
                title={s.label} aria-label={`Source ${id}: ${s.label}`}
                onClick={s.open} disabled={!s.open}>
          {id}
        </button>,
      );
    }
    last = at + match[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return <p className="as-text">{parts}</p>;
}

/** The thing behind each id, by name, and how to open it when it can be.
 *  Read from what the model was shown, so the two cannot disagree. */
function useSources(inc: AnomalyIncidentDetail, summary: Record<string, unknown> | undefined,
                    onAlarm: (id: string) => void, navigate: (to: string) => void) {
  return useMemo(() => {
    const named = new Map<string, Source>();
    const put = (id: unknown, label: string, open?: () => void) => {
      if (typeof id === 'string' && id) named.set(id, { id, label, open });
    };
    const s = (summary ?? {}) as Record<string, any>;
    put('I', inc.title);
    put('DATA', 'How current the platform’s data is');
    if (s.response) put(s.response.id, 'Response guidance for this incident');
    for (const c of s.cause ?? []) put(c.id, `${c.device}: ${humanise(c.condition)}`);
    for (const r of s.rooms ?? []) {
      const room = (inc.evidence.by_room ?? []).find((b) => r.id === `M-${(b.room_id ?? '').slice(0, 8)}`);
      put(r.id, `${r.room}: ${r.alarms} alarms on ${r.devices} devices`,
          room?.room_id ? () => navigate(`/?room=${room.room_id}`) : undefined);
    }
    for (const g of s.conditions_by_kind ?? []) {
      put(g.id, `${g.alarms.toLocaleString()} × ${humanise(g.condition)} on ${humanise(g.device_type)}`);
    }
    for (const t of s.timeline ?? []) put(t.id, `${written(t.at)} ${t.what}`);
    for (const h of s.earlier_incidents_on_this_machine ?? []) {
      const earlier = (inc.record?.earlier ?? []).find((e) => h.id === `H-${e.id.slice(0, 8)}`);
      put(h.id, `Earlier incident: ${h.title}`,
          earlier ? () => navigate(`/incidents/${earlier.id}`) : undefined);
    }
    return (id: string): Source => {
      const known = named.get(id);
      if (known) return known;
      if (id.startsWith('A-')) {
        const a = inc.alarms.find((x) => x.id.startsWith(id.slice(2)));
        if (a) {
          return { id, label: `${a.device_name}: ${humanise(a.alarm_type)}`, open: () => onAlarm(a.id) };
        }
      }
      if (id.startsWith('D-')) {
        const a = inc.alarms.find((x) => x.device_id.startsWith(id.slice(2)));
        if (a) return { id, label: a.device_name, open: () => navigate(`/devices/${a.device_id}`) };
      }
      if (id.startsWith('S-')) return { id, label: `A reading: ${humanise(id.slice(11))}` };
      return { id, label: 'Something the assistant looked up' };
    };
  }, [inc, summary, onAlarm, navigate]);
}
