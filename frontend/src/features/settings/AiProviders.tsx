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
  const [models, setModels] = useState<Record<string, string[]>>({});
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmOff, setConfirmOff] = useState(false);

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['llm-providers'] });
    void qc.invalidateQueries({ queryKey: ['llm-status'] });
  };

  const current = editing && editing !== 'new' ? providers.find((p) => p.id === editing) ?? null : null;
  const kind: LlmKind | undefined = kinds.find((k) => k.id === draft.kind);

  const open = (p: LlmProvider | null) => {
    setNote(null); setConfirmDelete(false);
    if (p) {
      setEditing(p.id);
      setDraft({ kind: p.kind, name: p.name, model: p.model, base_url: p.base_url,
                 api_key: '', on_site: p.on_site, timeout_s: String(p.timeout_s) });
    } else {
      setEditing('new');
      setDraft(blank(kinds[0]?.id ?? 'anthropic', defaultTimeout));
    }
  };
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
  const listModels = useMutation({
    mutationFn: (id: string) => api.llmProviderModels(id),
    onSuccess: (r, id) => setModels((m) => ({ ...m, [id]: r.models })),
  });

  const suggestions = useMemo(() => {
    const listed = current ? models[current.id] : undefined;
    return listed ?? kind?.models ?? [];
  }, [current, models, kind]);

  const problem = (() => {
    if (!draft.name.trim()) return 'Give it a name.';
    if (!draft.model.trim()) return 'A model name is needed.';
    if (kind?.needs_key && !draft.api_key && !current?.api_key_set) return `${kind.label} needs an API key.`;
    if (kind && !kind.vendor && !kind.default_base_url && !draft.base_url.trim()) return 'An address is needed.';
    return null;
  })();

  const failure = save.error ?? activate.error ?? turnOff.error ?? remove.error ?? test.error ?? listModels.error;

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
                      onChange={(e) => setDraft({ ...blank(e.target.value, defaultTimeout), name: draft.name })}>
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
              <span>Model</span>
              <div style={{ display: 'flex', gap: 8 }}>
                <input value={draft.model} list="llm-models" maxLength={120} style={{ flex: 1 }}
                       placeholder={kind.models[0] ?? 'The model name the provider uses'}
                       onChange={(e) => setDraft({ ...draft, model: e.target.value })} />
                <button type="button" disabled={!current || listModels.isPending}
                        title={current ? 'Ask the provider which models this key can use'
                          : 'Save first to list models'}
                        onClick={() => current && listModels.mutate(current.id)}>
                  {listModels.isPending ? 'Listing…' : current ? 'List models' : 'Save first to list models'}
                </button>
              </div>
              <datalist id="llm-models">
                {suggestions.map((m) => <option key={m} value={m} />)}
              </datalist>
              {current && models[current.id] && (
                <em className="hint">
                  {models[current.id].length === 0 ? 'The provider listed no models.'
                    : `${models[current.id].length} models listed. Start typing to choose one.`}
                </em>
              )}
            </label>

            <label>
              <span>API key{kind.needs_key ? '' : ' (optional)'}</span>
              <input type="password" autoComplete="new-password" value={draft.api_key}
                     onChange={(e) => setDraft({ ...draft, api_key: e.target.value })} />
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
                     onChange={(e) => setDraft({ ...draft, base_url: e.target.value })} />
              <em className="hint">
                {kind.vendor
                  ? `Leave empty to use ${kind.default_base_url || `${kind.recipient}’s own address`}. Set it only when requests go through a gateway.`
                  : 'Where your model server answers. It usually ends in /v1.'}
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
    </div>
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
