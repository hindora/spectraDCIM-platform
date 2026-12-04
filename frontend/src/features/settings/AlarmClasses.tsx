import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, atLeast, type AlarmClass, type ResponseClass } from '../../api/client';
import { Notice } from '../../components/Notice';
import { usePaged } from '../../components/Pagination';
import { humanise, relativeTime } from '../../lib/format';

/** Alarm or alert, for every condition the platform can raise: the ones with a
 *  rule here, and the ones a device reports by itself, which have no rule to
 *  edit. Where nobody has decided, severity does. */

const DEVICE_WORDS: Record<string, string> = {
  sensor: 'Sensors in a rack',
  instrument: 'Other sensors (smoke, fuel, gas, water)',
};

function appliesTo(c: AlarmClass): string {
  if (c.instance) return 'This equipment alarm point';
  if (c.device_type) return DEVICE_WORDS[c.device_type] ?? humanise(c.device_type);
  return c.alarm_type === 'endpoint_unreachable' ? 'Any device not decided below' : 'Every device';
}

export const bySeverity = (effective: ResponseClass | null) =>
  effective ? `by default (${effective})` : 'by severity';

const keyOf = (c: AlarmClass) => `${c.alarm_type}|${c.instance}|${c.device_type}`;

type Show = 'all' | 'alarm' | 'alert' | 'undecided';

export function AlarmClasses() {
  const qc = useQueryClient();
  const admin = atLeast('admin');
  const q = useQuery({ queryKey: ['alarm-classes'], queryFn: api.alarmClasses, staleTime: 30_000 });
  const [text, setText] = useState('');
  const [show, setShow] = useState<Show>('all');
  const all = useMemo(() => q.data?.items ?? [], [q.data]);
  const rows = useMemo(() => {
    const t = text.trim().toLowerCase();
    return all.filter((c) => (show === 'all'
      || (show === 'undecided' ? c.response_class == null : c.effective === show))
      && (!t || `${c.label} ${c.alarm_type} ${c.instance} ${appliesTo(c)}`.toLowerCase().includes(t)));
  }, [all, text, show]);
  const paged = usePaged(rows, { noun: 'conditions', always: true });

  const save = useMutation({
    mutationFn: ({ c, to }: { c: AlarmClass; to: ResponseClass | null }) => api.setAlarmClass({
      alarm_type: c.alarm_type, instance: c.instance, device_type: c.device_type,
      response_class: to,
    }),
    // Its severity follows, so the rules have moved as well.
    onSuccess: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['alarm-classes'] }),
      qc.invalidateQueries({ queryKey: ['alarm-rules'] }),
    ]),
  });

  return (
    <>
      <p className="subtitle">
        An <b>alarm</b> needs a response now. An <b>alert</b> needs attention, not now. The choice
        covers every way a condition is reported, and applies to what is raised from now on.
        Severity follows it: an alert is at most minor, an alarm at least major.
      </p>
      {save.error && <Notice tone="error">{(save.error as Error).message}</Notice>}
      {q.isError && <Notice tone="error">The conditions could not be read.</Notice>}

      <div className="toolbar" style={{ display: 'flex', gap: 10, margin: '12px 0', flexWrap: 'wrap' }}>
        <input value={text} onChange={(e) => setText(e.target.value)} aria-label="Search conditions"
               placeholder="Search by condition or device type…" style={{ minWidth: 280 }} />
        <select value={show} onChange={(e) => setShow(e.target.value as Show)}
                aria-label="Which conditions">
          <option value="all">All conditions</option>
          <option value="alarm">Alarms</option>
          <option value="alert">Alerts</option>
          <option value="undecided">Not decided</option>
        </select>
      </div>

      {q.isLoading && <p className="muted">Loading…</p>}
      <div className="asset-scroll">
        <table>
          <thead>
            <tr>
              <th>Condition</th><th>Applies to</th><th>Severity of its rules</th>
              <th>Alarm or alert</th><th>Decided</th>
            </tr>
          </thead>
          <tbody>
            {paged.rows.map((c) => {
              const saving = save.isPending && keyOf(save.variables.c) === keyOf(c);
              return (
                <tr key={keyOf(c)}>
                  <td><b>{c.label}</b><div className="muted small">{c.instance || c.alarm_type}</div></td>
                  <td className="muted">{appliesTo(c)}</td>
                  <td className="muted">
                    {c.severities.length ? c.severities.map((s) => s.toLowerCase()).join(', ')
                      : c.device_type ? '–' : 'as reported'}
                  </td>
                  <td>
                    {admin ? (
                      <select value={c.response_class ?? ''} disabled={save.isPending}
                              aria-label={`${c.label}, ${appliesTo(c)}: alarm or alert`}
                              onChange={(e) => save.mutate({ c, to: (e.target.value || null) as ResponseClass | null })}>
                        <option value="alarm">alarm</option>
                        <option value="alert">alert</option>
                        <option value="">{c.response_class ? 'by default' : bySeverity(c.effective)}</option>
                      </select>
                    ) : (c.response_class ?? bySeverity(c.effective))}
                  </td>
                  <td className="muted small">
                    {saving ? 'Saving…' : !c.response_class ? '–'
                      : c.edited_by ? `${c.edited_by} ${relativeTime(c.edited_at)}` : 'shipped'}
                  </td>
                </tr>
              );
            })}
            {!q.isLoading && !q.isError && rows.length === 0 && (
              <tr><td colSpan={5} className="muted">No condition matches that.</td></tr>
            )}
          </tbody>
        </table>
      </div>
      {paged.foot}
    </>
  );
}
