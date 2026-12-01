import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ApiError, api, atLeast, type LlmKind, type LlmProvider, type LlmProviderBody,
} from '../../api/client';
import { relativeTime } from '../../lib/format';
import { Notice } from '../../components/Notice';

/** Settings > AI providers (docs/41 section 4 and 13.1).
 *
 *  Which language model the assistant uses is an administrator's decision,
 *  made here: a provider is added, tested, and put in use. One is in use at
 *  a time, and only one whose current settings have answered a test. None
 *  in use means the assistant is off, which is how an install starts.
 *
 *  The page says, wherever a provider is named, whether what is sent to it
 *  leaves the site - in words, because that is the fact a reader came for. */

type Draft = {
  kind: string; name: string; model: string; base_url: string;
  api_key: string; on_site: boolean; timeout_s: string;
};

/** The model list's last entry: type a name the list does not have. */
const OTHER = '__other__';

const blank = (kind: string, timeout: number): Draft => ({
  kind, name: '', model: '', base_url: '', api_key: '', on_site: false,
  timeout_s: String(timeout),
});

function errText(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 403) return 'Only an admin can change AI providers.';
    return sentence(e.message);
  }
  return String(e);
}

/** The server's reasons are lower-case clauses; a notice shows a sentence. */
const sentence = (s: string) => {
  const t = s.trim();
  if (!t) return t;
  const cap = t[0].toUpperCase() + t.slice(1);
  return /[.!?…]$/.test(cap) ? cap : `${cap}.`;
};

/** Where what is sent goes, in words. Never by colour alone. */
function whereData(p: Pick<LlmProvider, 'leaves_site'>): string {
  return p.leaves_site ? 'Leaves site' : 'Stays on site';
}

export function AiProviders() {
  const qc = useQueryClient();
  const isAdmin = atLeast('admin');
  const kindsQ = useQuery({ queryKey: ['llm-kinds'], queryFn: api.llmKinds, enabled: isAdmin });
  const listQ = useQuery({ queryKey: ['llm-providers'], queryFn: api.llmProviders, enabled: isAdmin });
  const statusQ = useQuery({ queryKey: ['llm-status'], queryFn: api.llmStatus });

  const kinds = kindsQ.data?.kinds ?? [];
  const defaultTimeout = kindsQ.data?.limits.default_timeout_s ?? 60;
  const providers = listQ.data?.providers ?? [];

  /** `null` closed, `'new'` adding, otherwise the id being edited. */
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft>(blank('anthropic', 60));
  const [note, setNote] = useState<{ tone: 'ok' | 'info' | 'warn'; text: string } | null>(null);
  /** The key and address as last left, which is what the model list is asked with. */
  const [conn, setConn] = useState({ api_key: '', base_url: '', v: 0 });
  /** The model is being typed by hand instead of chosen from the list. */
  const [custom, setCustom] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmOff, setConfirmOff] = useState(false);

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['llm-providers'] });
    void qc.invalidateQueries({ queryKey: ['llm-status'] });
  };

  const current = editing && editing !== 'new' ? providers.find((p) => p.id === editing) ?? null : null;
  const kind: LlmKind | undefined = kinds.find((k) => k.id === draft.kind);

  const open = (p: LlmProvider | null) => {
    setNote(null); setConfirmDelete(false); setCustom(false);
    if (p) {
      setEditing(p.id);
      setDraft({ kind: p.kind, name: p.name, model: p.model, base_url: p.base_url,
                 api_key: '', on_site: p.on_site, timeout_s: String(p.timeout_s) });
      setConn((c) => ({ api_key: '', base_url: p.base_url, v: c.v + 1 }));
    } else {
      setEditing('new');
      setDraft(blank(kinds[0]?.id ?? 'anthropic', defaultTimeout));
      setConn((c) => ({ api_key: '', base_url: '', v: c.v + 1 }));
    }
  };
  /** Take the key and address as they now stand, if either changed. */
  const commitConn = () => setConn((c) => (
    c.api_key === draft.api_key && c.base_url === draft.base_url ? c
      : { api_key: draft.api_key, base_url: draft.base_url, v: c.v + 1 }));
  // A provider deleted or renamed elsewhere must not leave its form open.
  useEffect(() => {
    if (editing && editing !== 'new' && listQ.data && !current) setEditing(null);
  }, [editing, listQ.data, current]);

  const body = (): LlmProviderBody => {
    const b: LlmProviderBody = {
      name: draft.name, model: draft.model, base_url: draft.base_url,
      on_site: draft.on_site, timeout_s: Number(draft.timeout_s),
    };
    if (editing === 'new') b.kind = draft.kind;
    // Write-only: an empty field on an edit means "keep the saved key".
    if (draft.api_key) b.api_key = draft.api_key;
    return b;
  };

  const save = useMutation({
    mutationFn: () => (editing === 'new'
      ? api.createLlmProvider(body()) : api.updateLlmProvider(editing!, body())),
    onSuccess: (saved) => {
      // A save that took the provider out of use switched the assistant off.
      if (saved.taken_out_of_use) qc.setQueryData(['llm-status'], { enabled: false });
      refresh();
      setEditing(null);
      setNote(saved.taken_out_of_use
        ? { tone: 'warn', text: `Saved. “${saved.name}” was taken out of use because its settings changed. Test it and make it active again.` }
        : saved.tested_ok
          ? { tone: 'ok', text: `Saved “${saved.name}”.` }
          : { tone: 'info', text: `Saved “${saved.name}”. Test it before it can be made active.` });
    },
  });

  const [testing, setTesting] = useState<string | null>(null);
  const test = useMutation({
    mutationFn: (id: string) => { setTesting(id); setNote(null); return api.testLlmProvider(id); },
    onSuccess: (r) => {
      refresh();
      setNote(r.ok
        ? { tone: 'ok', text: `“${r.provider.name}” passed in ${r.ms.toLocaleString()} ms. ${r.detail}` }
        : { tone: 'warn', text: `“${r.provider.name}” failed its test. ${r.detail}` });
    },
    onSettled: () => setTesting(null),
  });

  const activate = useMutation({
    mutationFn: (id: string) => api.activateLlmProvider(id),
    onSuccess: (p) => {
      // The banner changes with the click, from the answer in hand: left to
      // the refetch it said "off" for a second or two beside a row that
      // already read "In use".
      qc.setQueryData(['llm-status'], {
        enabled: true, name: p.name, kind: p.kind, kind_label: p.kind_label,
        recipient: p.recipient, model: p.model, leaves_site: p.leaves_site,
      });
      refresh();
      setNote({ tone: 'ok', text: `The assistant now uses “${p.name}”.` });
    },
  });
  const turnOff = useMutation({
    mutationFn: () => api.deactivateLlm(),
    onSuccess: () => {
      qc.setQueryData(['llm-status'], { enabled: false });
      refresh(); setConfirmOff(false);
      // The banner says it; a second notice saying the same would be noise.
      setNote(null);
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteLlmProvider(id),
    onSuccess: () => { refresh(); setEditing(null); setNote({ tone: 'info', text: 'Provider deleted.' }); },
  });

  // The model field lists what the provider offers, by itself, as soon as
  // the form has enough to ask: a key for a vendor, an address for a server
  // of your own. `conn` is the key and address as last left (on blur), so a
  // key being typed is not sent to the provider a character at a time.
  const needsAddress = !!kind && !kind.vendor && !kind.default_base_url;
  const canList = editing !== null && !!kind
    && (!kind.needs_key || !!conn.api_key || !!current?.api_key_set)
    && (!needsAddress || !!conn.base_url.trim());
  const modelsQ = useQuery({
    // The key itself stays out of the cache key: `conn.v` changes when it does.
    queryKey: ['llm-models', draft.kind, current?.id ?? 'new', conn.base_url, conn.v],
    queryFn: () => api.llmModels({
      kind: draft.kind, base_url: conn.base_url,
      ...(conn.api_key ? { api_key: conn.api_key } : {}),
      ...(current ? { provider_id: current.id } : {}),
    }),
    enabled: canList, retry: false, staleTime: 5 * 60_000, gcTime: 0,
  });
  const options = useMemo(() => {
    const listed = canList ? modelsQ.data?.models : undefined;
    const base = listed ?? kind?.models ?? [];
    // The saved model stays choosable even when the provider no longer lists it.
    return draft.model && !custom && !base.includes(draft.model) ? [draft.model, ...base] : base;
  }, [canList, modelsQ.data, kind, draft.model, custom]);

  const problem = (() => {
    if (!draft.name.trim()) return 'Give it a name.';
    if (!draft.model.trim()) return 'A model name is needed.';
    if (kind?.needs_key && !draft.api_key && !current?.api_key_set) return `${kind.label} needs an API key.`;
    if (kind && !kind.vendor && !kind.default_base_url && !draft.base_url.trim()) return 'An address is needed.';
    return null;
  })();

  const failure = save.error ?? activate.error ?? turnOff.error ?? remove.error ?? test.error;

  return (
    <div className="stack">
      <div>
        <h2>AI providers</h2>
        <p className="subtitle">
          The language model the assistant uses. One provider is in use at a time.
        </p>
      </div>

      {!isAdmin && <Notice tone="info">Only an admin can change AI providers.</Notice>}
      {(listQ.error || kindsQ.error) && (
        <Notice tone="error">Could not load the providers: {errText(listQ.error ?? kindsQ.error)}</Notice>
      )}

      <StatusBanner status={statusQ.data} count={providers.length} isAdmin={isAdmin}
                    confirmOff={confirmOff} setConfirmOff={setConfirmOff}
                    busy={turnOff.isPending} onOff={() => turnOff.mutate()} />

      {failure && <Notice tone="error">{errText(failure)}</Notice>}
      {note && <Notice tone={note.tone} role="status">{note.text}</Notice>}

      {isAdmin && (
        <fieldset className="proto">
          <legend>Providers</legend>
          {providers.length === 0 && listQ.data ? (
            <p className="muted">
              No provider is configured, so the assistant is off. Add one, test it, and make it active.
            </p>
          ) : (
            <div className="table-frame">
              <table>
                <thead>
                  <tr>
                    <th>Name</th><th>Type</th><th>Model</th><th>Data</th>
                    <th>Last test</th><th>Use</th><th />
                  </tr>
                </thead>
                <tbody>
                  {providers.map((p) => (
                    <tr key={p.id}>
                      <td>{p.name}</td>
                      <td>{p.kind_label}</td>
                      <td className="mono">{p.model}</td>
                      <td className={p.leaves_site ? 'warn' : undefined}>{whereData(p)}</td>
                      <td><LastTest p={p} testing={testing === p.id} /></td>
                      <td>
                        {p.is_active ? <b>In use</b> : (
                          <button disabled={!p.tested_ok || activate.isPending}
                                  title={p.tested_ok ? `Use ${p.name} for the assistant`
                                    : 'Test it first: only a provider that passed its test can be made active'}
                                  onClick={() => { setNote(null); activate.mutate(p.id); }}>
                            Make active
                          </button>
                        )}
                      </td>
                      <td style={{ whiteSpace: 'nowrap' }}>
                        <button disabled={testing !== null} onClick={() => test.mutate(p.id)}>
                          {testing === p.id ? 'Testing…' : 'Test'}
                        </button>{' '}
                        <button onClick={() => open(p)}>Edit</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {editing === null && (
            <div style={{ marginTop: 10 }}>
              <button className="primary" onClick={() => open(null)} disabled={kinds.length === 0}>
                Add a provider
              </button>
            </div>
          )}
        </fieldset>
      )}

      {isAdmin && editing !== null && kind && (
        <fieldset className="proto">
          <legend>{editing === 'new' ? 'Add a provider' : `Edit ${current?.name ?? 'provider'}`}</legend>
          <div className="form-grid">
            <label>
              <span>Type</span>
              <select value={draft.kind} disabled={editing !== 'new'}
                      onChange={(e) => {
                        // Another type is another provider's key, address and models.
                        setDraft({ ...blank(e.target.value, defaultTimeout), name: draft.name });
                        setConn((c) => ({ api_key: '', base_url: '', v: c.v + 1 }));
                        setCustom(false);
                      }}>
                {kinds.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
              </select>
              <em className="hint">
                {kind.note}{editing !== 'new' ? ' The type cannot be changed; add a new provider for a different one.' : ''}
              </em>
            </label>

            <label>
              <span>Name</span>
              <input value={draft.name} maxLength={60} placeholder="What you will call it in this list"
                     onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            </label>

            <label>
              <span>API key{kind.needs_key ? '' : ' (optional)'}</span>
              <input type="password" autoComplete="new-password" value={draft.api_key}
                     onChange={(e) => setDraft({ ...draft, api_key: e.target.value })}
                     onBlur={commitConn} />
              <em className="hint">
                {current?.api_key_set
                  ? `Saved${current.api_key_hint && current.api_key_hint !== 'saved' ? `, ends ${current.api_key_hint}` : ''}. Leave empty to keep it.`
                  : kind.needs_key ? 'Stored encrypted. It is never shown again.'
                    : 'Only if your server asks for one. Stored encrypted.'}
              </em>
            </label>

            <label>
              <span>Address{kind.vendor ? ' (optional)' : ''}</span>
              <input value={draft.base_url} maxLength={300}
                     placeholder={kind.default_base_url || 'http://10.0.0.5:11434/v1'}
                     onChange={(e) => setDraft({ ...draft, base_url: e.target.value })}
                     onBlur={commitConn} />
              <em className="hint">
                {kind.vendor
                  ? `Leave empty to use ${kind.default_base_url || `${kind.recipient}’s own address`}. Set it only when requests go through a gateway.`
                  : 'Where your model server answers. It usually ends in /v1.'}
              </em>
            </label>

            {/* After the key and the address, because they are what the list
                is asked with. Chosen from the provider's own list, which
                loads by itself; typed only when the list cannot be had. */}
            <label>
              <span>Model</span>
              {options.length > 0 && !custom ? (
                <select value={options.includes(draft.model) ? draft.model : ''}
                        onChange={(e) => {
                          if (e.target.value === OTHER) { setCustom(true); setDraft({ ...draft, model: '' }); }
                          else setDraft({ ...draft, model: e.target.value });
                        }}>
                  <option value="" disabled>Choose a model</option>
                  {options.map((m) => <option key={m} value={m}>{m}</option>)}
                  <option value={OTHER}>Another model, typed by name…</option>
                </select>
              ) : (
                <div style={{ display: 'flex', gap: 8 }}>
                  <input value={draft.model} maxLength={120} style={{ flex: 1 }}
                         placeholder="The model name, exactly as the provider writes it"
                         onChange={(e) => setDraft({ ...draft, model: e.target.value })} />
                  {options.length > 0 && (
                    <button type="button" onClick={() => { setCustom(false); setDraft({ ...draft, model: '' }); }}>
                      Choose from the list
                    </button>
                  )}
                </div>
              )}
              <em className={`hint${canList && modelsQ.error ? ' bad' : ''}`}>
                {!canList
                  ? (kind.needs_key && !current?.api_key_set && !conn.api_key
                    ? `Enter the API key and every model it can use is listed here.${kind.models.length ? ' Until then, the usual ones.' : ''}`
                    : 'Enter the address and the models it serves are listed here.')
                  : modelsQ.isFetching ? `Asking ${kind.vendor ? kind.recipient : 'the server'} for its models…`
                    : modelsQ.error
                      ? `${errText(modelsQ.error)}${kind.models.length ? ' Showing the usual ones.' : ' Type the model name.'}`
                      : `${(modelsQ.data?.models.length ?? 0).toLocaleString()} models ${kind.vendor ? 'this key can use' : 'on this server'}.`}
              </em>
            </label>

            {!kind.vendor && (
              <label className="switch">
                <input type="checkbox" checked={draft.on_site}
                       onChange={(e) => setDraft({ ...draft, on_site: e.target.checked })} />
                <span>Runs on our own servers</span>
                <em className="hint">
                  Tick this only if nothing sent to that address leaves your network.
                  The page then tells operators their questions stay on site.
                </em>
              </label>
            )}

            <label>
              <span>Timeout (seconds)</span>
              <input type="number" min={5} max={600} value={draft.timeout_s} style={{ width: 110 }}
                     onChange={(e) => setDraft({ ...draft, timeout_s: e.target.value })} />
              <em className="hint">How long to wait for an answer. A self-hosted model may need longer.</em>
            </label>
          </div>

          <Notice tone={kind.vendor || !draft.on_site ? 'warn' : 'ok'} className="notice-compact">
            {kind.vendor
              ? `Questions and the incident data used to answer them will be sent to ${kind.recipient}.`
              : draft.on_site
                ? 'Questions and the incident data used to answer them stay on your network.'
                : 'Questions and the incident data used to answer them will be sent to that address. Tick “Runs on our own servers” if it is yours.'}
          </Notice>

          <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 10, flexWrap: 'wrap' }}>
            <button className="primary" disabled={!!problem || save.isPending}
                    onClick={() => { setNote(null); save.mutate(); }}>
              {save.isPending ? 'Saving…' : 'Save'}
            </button>
            <button onClick={() => { setEditing(null); save.reset(); }}>Cancel</button>
            {problem && <span className="muted">{problem}</span>}
            {current && (
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center' }}>
                {current.is_active ? (
                  <span className="muted">In use, so it cannot be deleted. Turn the assistant off first.</span>
                ) : confirmDelete ? (
                  <>
                    <button disabled={remove.isPending} onClick={() => remove.mutate(current.id)}>
                      {remove.isPending ? 'Deleting…' : `Delete ${current.name}`}
                    </button>
                    <button onClick={() => setConfirmDelete(false)}>Keep it</button>
                  </>
                ) : (
                  <button onClick={() => setConfirmDelete(true)}>Delete</button>
                )}
              </span>
            )}
          </div>
        </fieldset>
      )}
      {isAdmin && <EquipmentActions />}
      {isAdmin && <Usage />}
    </div>
  );
}

const secs = (ms: number | null | undefined) => (ms == null ? '—' : `${(ms / 1000).toFixed(1)} s`);
const num = (n: number | null | undefined) => (n == null ? '—' : Number(n).toLocaleString());

/** What the assistant has used and how long its model took: by day, and the
 *  latest answers one by one. It shows who asked and never what - a
 *  conversation is its owner's, and this is a meter. */
/** Whether the assistant may propose actions on equipment. Off until an
 *  administrator turns it on; a proposal is still only a card that a person
 *  confirms with the device's name typed. */
function EquipmentActions() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['assistant-settings'], queryFn: api.assistantSettings });
  const save = useMutation({
    mutationFn: (on: boolean) => api.setAssistantSettings(on),
    onSuccess: (d) => qc.setQueryData(['assistant-settings'], d),
  });
  if (q.error) return <Notice tone="error">Could not load the assistant's settings: {errText(q.error)}</Notice>;
  if (!q.data) return null;
  // What was just clicked, while it is being saved: the box follows the
  // hand, and falls back to the stored value if the save is refused.
  const on = save.isPending && save.variables !== undefined ? save.variables : q.data.device_actions;
  return (
    <fieldset className="proto">
      <legend>Actions on equipment</legend>
      <label className="check" style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
        <input type="checkbox" checked={on} disabled={save.isPending}
               onChange={(e) => save.mutate(e.target.checked)} />
        {' '}Let the assistant suggest switching a PDU outlet or a server's power
      </label>
      <p className="muted">
        {on
          ? 'On. When an operator asks for it, the assistant shows a card that says what would go dark. Nothing runs until that person types the device\'s name and confirms, with their own access.'
          : 'Off. The assistant answers, and can suggest acknowledging, a ticket or a closing note. It cannot suggest anything that switches equipment.'}
        {q.data.device_actions_by && q.data.device_actions_at
          ? ` Last changed by ${q.data.device_actions_by}, ${relativeTime(q.data.device_actions_at)}.` : ''}
      </p>
      {save.error && <Notice tone="error">Could not save: {errText(save.error)}</Notice>}
    </fieldset>
  );
}

function Usage() {
  const q = useQuery({ queryKey: ['assistant-usage'], queryFn: () => api.assistantUsage(7),
                       refetchInterval: 60_000 });
  const data = q.data;
  if (q.error) return <Notice tone="error">Could not load the usage: {errText(q.error)}</Notice>;
  if (!data) return null;
  return (
    <fieldset className="proto">
      <legend>Usage, last {data.days} days</legend>
      {data.by_day.length === 0 ? (
        <p className="muted">No question has been answered yet.</p>
      ) : (
        <>
          <div className="table-frame">
            <table>
              <thead>
                <tr>
                  <th>Day</th><th className="num">Answers</th><th className="num">Not shown</th>
                  <th className="num">Requests</th><th className="num">Tokens in</th>
                  <th className="num">Tokens out</th><th className="num">Model, typical</th>
                  <th className="num">Model, slowest</th><th className="num">Helpful</th>
                </tr>
              </thead>
              <tbody>
                {data.by_day.map((d) => (
                  <tr key={d.day}>
                    <td>{new Date(d.day).toLocaleDateString([], { month: 'short', day: 'numeric' })}</td>
                    <td className="num">{num(d.answers)}</td>
                    <td className="num" title="Rejected by the source check, declined, cut off or unfinished">
                      {num(d.rejected + d.other)}
                    </td>
                    <td className="num">{num(d.requests)}</td>
                    <td className="num">{num(d.tokens_in)}</td>
                    <td className="num">{num(d.tokens_out)}</td>
                    <td className="num">{secs(d.median_model_ms)}</td>
                    <td className="num">{secs(d.slowest_model_ms)}</td>
                    <td className="num">{d.helpful} / {d.helpful + d.not_helpful}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted" style={{ margin: '10px 0 6px' }}>The latest answers:</p>
          <div className="table-frame">
            <table>
              <thead>
                <tr>
                  <th>When</th><th>Who</th><th>Model</th><th>Outcome</th>
                  <th className="num">Requests</th><th className="num">Lookups</th>
                  <th className="num">Model time</th><th className="num">Whole answer</th>
                  <th className="num">Tokens</th>
                </tr>
              </thead>
              <tbody>
                {data.latest.map((a) => (
                  <tr key={a.id}>
                    <td className="muted">{relativeTime(a.created_at)}</td>
                    <td>{a.username}</td>
                    <td className="mono">{a.model}</td>
                    <td className={a.status === 'answered' ? undefined : 'warn'}>
                      {a.status === 'answered' ? 'Answered' : a.status.replace('_', ' ')}
                    </td>
                    <td className="num">{num(a.requests)}</td>
                    <td className="num">{a.lookups}</td>
                    <td className="num">{secs(a.model_ms)}</td>
                    <td className="num">{secs(a.total_ms)}</td>
                    <td className="num">{a.tokens_in == null ? '—' : num(a.tokens_in + (a.tokens_out ?? 0))}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted" style={{ marginTop: 8 }}>
            Model time is how long the provider took to answer; the rest of an answer’s time is this
            system reading the incident. A question whose model could not be reached is not counted here.
          </p>
        </>
      )}
    </fieldset>
  );
}

/** Whether the assistant is on, what it uses, and where questions go. */
function StatusBanner({ status, count, isAdmin, confirmOff, setConfirmOff, busy, onOff }: {
  status: Awaited<ReturnType<typeof api.llmStatus>> | undefined;
  count: number; isAdmin: boolean; confirmOff: boolean;
  setConfirmOff: (v: boolean) => void; busy: boolean; onOff: () => void;
}) {
  if (!status) return null;
  if (!status.enabled) {
    return (
      <Notice tone="info">
        {count === 0
          ? 'The assistant is off. Add a provider and make it active to turn it on.'
          : 'The assistant is off. No provider is in use.'}
      </Notice>
    );
  }
  return (
    <Notice tone={status.leaves_site ? 'warn' : 'ok'}
            action={isAdmin ? (confirmOff ? (
              <>
                <button disabled={busy} onClick={onOff}>{busy ? 'Turning off…' : 'Turn it off for everyone'}</button>
                <button onClick={() => setConfirmOff(false)}>Keep it on</button>
              </>
            ) : <button onClick={() => setConfirmOff(true)}>Turn assistant off</button>) : undefined}>
      The assistant is on. It uses “{status.name}” (<span className="mono">{status.model}</span>).{' '}
      {status.leaves_site
        ? `Questions and the incident data used to answer them are sent to ${status.recipient}.`
        : 'Nothing is sent outside your network.'}
    </Notice>
  );
}

function LastTest({ p, testing }: { p: LlmProvider; testing: boolean }) {
  if (testing) return <span className="muted">Testing…</span>;
  if (p.tested_ok == null || !p.tested_at) return <span className="muted">Not tested</span>;
  return (
    <>
      <span className={p.tested_ok ? undefined : 'warn'}>
        {p.tested_ok ? 'Passed' : 'Failed'} {relativeTime(p.tested_at)}
        {p.tested_ok && p.tested_ms != null ? ` · ${p.tested_ms.toLocaleString()} ms` : ''}
      </span>
      {!p.tested_ok && p.tested_detail && (
        <div className="muted" style={{ fontSize: '0.76rem', maxWidth: 280, whiteSpace: 'normal' }}>
          {p.tested_detail}
        </div>
      )}
    </>
  );
}
