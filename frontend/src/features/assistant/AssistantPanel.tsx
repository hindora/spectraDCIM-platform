import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import {
  ApiError, api, type AnomalyIncidentDetail, type AssistantAnswer,
  type AssistantConversation, type AssistantMessage, type AssistantProposal,
} from '../../api/client';
import { Notice } from '../../components/Notice';
import { humanise } from '../../lib/format';
import './assistant.css';

/** The assistant, in the drawer on the incident page (docs/41 section 13.2).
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

/** Copies text, also where the page is not served over https: the async
 *  clipboard exists only in a secure context, and a LAN address is not one. */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* fall through to the older way */ }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove();
  return ok;
}

/** "Copy" that says "Copied" for two seconds. */
function useCopied(): [boolean, (text: string) => void] {
  const [done, setDone] = useState(false);
  const copy = (text: string) => {
    void copyText(text).then((ok) => {
      if (!ok) return;
      setDone(true);
      window.setTimeout(() => setDone(false), 2000);
    });
  };
  return [done, copy];
}

type GlyphKind = 'new' | 'copy' | 'close' | 'up' | 'down' | 'list' | 'send' | 'latest';

/** The panel's own small glyphs: the 16-unit grid and line weight of the
 *  page's action glyphs (components/ActionGlyph), a size down. */
function Glyph({ kind }: { kind: GlyphKind }) {
  const common = {
    width: 14, height: 14, viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor',
    strokeWidth: 1.4, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const,
    'aria-hidden': true, focusable: false as const, className: 'as-glyph',
  };
  switch (kind) {
    case 'new': return <svg {...common}><path d="M3 3h10v10H3z" /><path d="M8 5.6v4.8M5.6 8h4.8" /></svg>;
    case 'copy': return <svg {...common}><path d="M5.6 5.6h7.2v7.2H5.6z" /><path d="M3.2 10.4V3.2h7.2" /></svg>;
    case 'close': return <svg {...common}><path d="M4 4l8 8M12 4l-8 8" /></svg>;
    case 'list': return <svg {...common}><path d="M2.8 4.4h10.4M2.8 8h10.4M2.8 11.6h6.4" /></svg>;
    case 'send': return <svg {...common}><path d="M8 13V3.4M4.2 7.1L8 3.4l3.8 3.7" /></svg>;
    case 'latest': return <svg {...common}><path d="M8 3v9.6M4.2 8.9L8 12.6l3.8-3.7" /></svg>;
    case 'up':
    case 'down':
      return (
        <svg {...common} style={kind === 'down' ? { transform: 'rotate(180deg)' } : undefined}>
          <path d="M5.6 13V7.3l2.5-4.5c.9.1 1.5.9 1.3 1.8l-.5 2.2h3c.8 0 1.4.8 1.2 1.6l-.9 3.6c-.2.6-.7 1-1.3 1H5.6z" />
          <path d="M2.8 7.3h2.8V13H2.8z" />
        </svg>
      );
  }
}

type Starter = { q: string; hint: string };

/** Where a conversation can start, by what the reader gets back. */
function starters(open: boolean): Starter[] {
  return open ? [
    { q: 'Why was this incident created?', hint: 'The cause, and how it was worked out' },
    { q: 'What is affected right now?', hint: 'Rooms, devices and how hot they are' },
    { q: 'What should I do first?', hint: 'The response guidance for this kind of failure' },
    { q: 'Summarise this for shift handover.', hint: 'A short account to pass on' },
  ] : [
    { q: 'Why was this incident created?', hint: 'The cause, and how it was worked out' },
    { q: 'What was affected?', hint: 'Rooms, devices and peak temperatures' },
    { q: 'What ended it?', hint: 'What cleared, and when' },
    { q: 'Summarise this for shift handover.', hint: 'A short account to pass on' },
  ];
}

/** What is worth asking next, once the first answer is in. */
function followUps(open: boolean): string[] {
  return open
    ? ['Which rooms are hottest right now?', 'Which alarms are still open?',
       'Has this machine failed before?']
    : ['How hot did the rooms get?', 'Has this machine failed before?',
       'Draft a closing note.', 'How long did the recovery take?'];
}

export function AssistantPanel({ inc, onAlarm, onClose }: {
  inc: AnomalyIncidentDetail; onAlarm: (id: string) => void;
  /** Closes whatever holds the panel: the drawer, or the sheet. */
  onClose?: () => void;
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

  // The newest message is brought into view; a reader who has scrolled back
  // to an earlier answer is offered the way down instead of being moved.
  const thread = useRef<HTMLDivElement>(null);
  const [atEnd, setAtEnd] = useState(true);
  const toEnd = (smooth = false) => {
    const el = thread.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
  };
  const onScroll = () => {
    const el = thread.current;
    if (el) setAtEnd(el.scrollHeight - el.scrollTop - el.clientHeight < 72);
  };
  const count = (conv?.messages.length ?? 0) + (asking ? 1 : 0) + (unsaved ? 1 : 0);
  useEffect(() => { toEnd(); }, [count]);

  const sources = useSources(inc, summaryQ.data?.summary, onAlarm, navigate);

  const full = !!conv && (conv.full || conv.closed);
  const input = useRef<HTMLTextAreaElement>(null);
  const submit = (text: string) => {
    const q = text.trim();
    if (!q || !conv || asking || full) return;
    setDraft('');
    ask.mutate(q);
    input.current?.focus();
  };
  // Opened to be typed into.
  useEffect(() => { if (conv && onClose) input.current?.focus(); }, [!!conv]);

  const asked = (conv?.messages ?? []).filter((m) => m.role === 'user').map((m) => m.text);
  const answers = (conv?.messages ?? []).filter((m) => m.role === 'assistant').length;
  const empty = !!conv && conv.messages.length === 0 && !asking && !unsaved;
  const next = !empty && !asking && !full && answers > 0
    ? [...followUps(open), ...starters(open).map((s) => s.q)]
        .filter((q) => !asked.some((a) => a.trim().toLowerCase() === q.toLowerCase())).slice(0, 3)
    : [];
  const left = conv ? conv.max_questions - conv.questions : 0;

  const [copiedAll, copyAll] = useCopied();
  const transcript = () => [
    `Incident: ${inc.title}`,
    ...(conv?.messages ?? []).map((m) => (m.role === 'user'
      ? `\nQ (${clock(m.created_at)}): ${m.text}` : `A: ${m.text}`)),
  ].join('\n');

  return (
    <section className="as-panel" aria-label="Assistant">
      <header className="as-head">
        <div className="as-head-title">
          <h3>Assistant</h3>
          <p className="as-about" title={inc.title}>{inc.title}</p>
        </div>
        <div className="as-head-tools">
          {conv && conv.messages.length > 0 && (
            <>
              <button type="button" className="as-tool" title="Copy the whole conversation"
                      onClick={() => copyAll(transcript())}>
                <Glyph kind="copy" />{copiedAll ? 'Copied' : 'Copy all'}
              </button>
              <button type="button" className="as-tool" title="Start a new conversation"
                      disabled={restart.isPending || !!asking} onClick={() => restart.mutate()}>
                <Glyph kind="new" />New
              </button>
            </>
          )}
          {onClose && (
            <button type="button" className="as-tool" aria-label="Close the assistant"
                    title="Close (Esc)" onClick={onClose}>
              <Glyph kind="close" />Close
            </button>
          )}
        </div>
      </header>

      {convQ.isLoading && <p className="dv-empty">Opening the conversation…</p>}
      {convQ.error && <Notice tone="error">{errText(convQ.error)}</Notice>}

      {conv && (
        <div className="as-scroll">
          <div className="as-thread" ref={thread} onScroll={onScroll}
               role="log" aria-live="polite" aria-label="Conversation">
            {empty && (
              <div className="as-start">
                <p className="as-lede">
                  Ask about this incident. Every answer names the alarms, rooms and readings
                  it comes from, and each of those can be opened.
                </p>
                <span className="as-label">Start with</span>
                <ul className="as-starters">
                  {starters(open).map((s) => (
                    <li key={s.q}>
                      <button type="button" onClick={() => submit(s.q)}>
                        <b>{s.q}</b>
                        <span>{s.hint}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {conv.messages.map((m) => (m.role === 'user'
              ? <Question key={m.id} text={m.text} at={m.created_at} />
              : <Answer key={m.id} m={m} sources={sources} open={open} incidentId={inc.id} />))}
            {unsaved && (
              <>
                <Question text={unsaved.question} />
                <div className="as-answer is-unavailable">
                  <span className="as-who">Assistant</span>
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
                  <span className="as-who">Assistant</span>
                  <span className="as-working">
                    {waited < 4 ? 'Reading the incident…' : 'Working on an answer…'}
                  </span>
                  <span className="as-foot">
                    {waited}s{waited >= 8 ? ' · this can take up to 20 seconds' : ''}
                  </span>
                  <span className="as-progress" aria-hidden />
                </div>
              </>
            )}
            {next.length > 0 && (
              <div className="as-next">
                <span className="as-label">Ask next</span>
                {next.map((q) => (
                  <button key={q} type="button" onClick={() => submit(q)}>{q}</button>
                ))}
              </div>
            )}
          </div>
          {!atEnd && (
            <button type="button" className="as-jump" onClick={() => toEnd(true)}>
              <Glyph kind="latest" />Latest
            </button>
          )}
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
          <textarea ref={input} value={draft} rows={1} maxLength={2000} disabled={!!asking}
                    aria-label="Ask about this incident" placeholder="Ask about this incident…"
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(draft); }
                      // The last question back, to ask it again or change a word.
                      if (e.key === 'ArrowUp' && !draft && asked.length) {
                        e.preventDefault();
                        setDraft(asked[asked.length - 1]);
                      }
                    }} />
          <div className="as-ask-row">
            <span className="as-foot">
              {left <= 3 && conv.questions > 0
                ? `${left} ${left === 1 ? 'question' : 'questions'} left in this conversation`
                : asked.length && !draft ? 'Enter to ask · ↑ for your last question'
                  : 'Enter to ask · Shift+Enter for a new line'}
            </span>
            <button type="submit" className="primary as-send" disabled={!draft.trim() || !!asking}>
              <Glyph kind="send" />{asking ? 'Asking…' : 'Ask'}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}

function Question({ text, at }: { text: string; at?: string }) {
  return (
    <div className="as-question">
      <span className="as-who">You{at && <time> · {clock(at)}</time>}</span>
      <p>{text}</p>
    </div>
  );
}

const STATUS_NOTE: Record<string, string> = {
  rejected: 'The answer cited things that are not in this incident, so it was not shown.',
  declined: 'The assistant declined to answer.',
  too_long: 'The answer was cut off before it finished.',
  gave_up: 'The assistant kept looking things up and did not reach an answer.',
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
  const [copied, copy] = useCopied();
  const answered = m.status === 'answered';
  const [confirmed, unconfirmed] = splitUnconfirmed(m.text);
  const cited = (m.cited ?? []).map(sources);

  return (
    <div className={`as-answer${answered ? '' : ' is-refused'}`}>
      <span className="as-who">Assistant<time> · {clock(m.created_at)}</time>
        {open && answered && m.data_age_s != null && <span> · readings {age(m.data_age_s)} old</span>}
      </span>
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
          {cited.length > 0 && (
            <button type="button" className={`as-tool${showSources ? ' is-on' : ''}`}
                    aria-expanded={showSources} onClick={() => setShowSources((v) => !v)}>
              <Glyph kind="list" />{cited.length} {cited.length === 1 ? 'source' : 'sources'}
            </button>
          )}
          <button type="button" className="as-tool" onClick={() => copy(m.text)}>
            <Glyph kind="copy" />{copied ? 'Copied' : 'Copy'}
          </button>
          <span className="as-votes">
            <button type="button" className={`as-tool is-icon${helpful === true ? ' is-on' : ''}`}
                    aria-pressed={helpful === true} aria-label="Helpful" title="Helpful"
                    onClick={() => vote.mutate(true)}><Glyph kind="up" /></button>
            <button type="button" className={`as-tool is-icon${helpful === false ? ' is-on' : ''}`}
                    aria-pressed={helpful === false} aria-label="Not helpful" title="Not helpful"
                    onClick={() => vote.mutate(false)}><Glyph kind="down" /></button>
          </span>
        </div>
      )}
      {showSources && (
        <ul className="as-sources">
          {cited.map((s) => (
            <li key={s.id}>
              {s.open ? (
                <button type="button" onClick={s.open}>
                  <span className="as-id">{s.id}</span><span>{s.label}</span>
                </button>
              ) : (
                <div><span className="as-id">{s.id}</span><span>{s.label}</span></div>
              )}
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
