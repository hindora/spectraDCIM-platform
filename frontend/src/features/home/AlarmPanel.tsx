/** The panel behind an alarm counter: what is wrong, and what has been.
 *
 *  A full-window sheet that rises from the bottom rather than a dialog in the
 *  middle. The difference is not decoration: this is a work surface an
 *  operator reads down and searches, and a centred box with a scrollbar in it
 *  makes twenty rows feel like a peek at a list rather than the list.
 *
 *  Both tabs are one table of causes: an incident is a row, and so is an alarm
 *  nothing explains. Live is what is open, worst first; History is what was
 *  raised in a window, newest first. Everything in it is the server's
 *  arithmetic, from one read: the rows, the heading over them and the number
 *  beside each filter, because a headline that disagrees with the rows
 *  underneath it is the failure this whole area keeps producing.
 */

import { Fragment, useEffect, useRef, useState } from 'react';
import { keepPreviousData, useQuery, type UseQueryResult } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import {
  api,
  type Alarm,
  type AlarmCategory,
  type AlarmBoard,
  type AlarmBoardItem,
  type AlarmTaxonomy,
  type TrendWindow,
} from '../../api/client';
import { CategoryGlyph } from '../../components/CategoryGlyph';
import { StatusChip } from '../../components/StatusChip';
import { AlarmTrend, MAX_DAYS, TrendGlyph, daysBetween, isoDay, maxOpen } from './AlarmTrend';
import { Seg } from '../../components/estate';
import { ALARM_EVENTS, useInvalidateOn, useTopics } from '../../ws/useSocket';
import { AlarmDetailModal } from '../alarms/AlarmDetail';
import { Pagination } from '../../components/Pagination';
import { metaFor } from '../../components/alertMeta';
import { humanise, relativeTime } from '../../lib/format';
import { duration } from '../analytics/anomaly/format';
import { Notice } from '../../components/Notice';
import { LineSkeleton, SkeletonRows, useSwitching } from '../../components/Skeleton';

const SEVERITIES = ['critical', 'major', 'minor', 'warning'] as const;

/** Which population the whole panel is about.
 *
 *  `live` is what the counter that opened the panel is counting - a
 *  drill-down that disagreed with the number above it would be worse than no
 *  drill-down. `history` is what was raised in a window, open and over alike:
 *  what has happened here, and did the thing I fixed actually clear. One
 *  switch, held at the top, so the headline and the rows are always about the
 *  same thing. */
type Tab = 'live' | 'history';

/** The pressed facet chips, as the API takes them - every key is the
 *  query parameter it becomes. */
interface Facets {
  severity: string[]; detection: string[]; device_type: string[];
  response_class: string[]; state: string[]; standing: string[]; alarm_type: string[];
  /** Set only under a cause row, never by a chip: the lists a cause opens. */
  cause: string[];
}
const NO_FACETS: Facets = {
  severity: [], detection: [], device_type: [],
  response_class: [], state: [], standing: [], alarm_type: [], cause: [],
};
const FACET_KEYS = Object.keys(NO_FACETS) as (keyof Facets)[];
const facetsActive = (f: Facets) => FACET_KEYS.some((k) => f[k].length > 0);
/** The chips as part of a query key, so a change to any row refetches. */
const facetKey = (f: Facets) => FACET_KEYS.flatMap((k) => [k, ...f[k]]);

/** How far back the history tab looks. Daily bars up to a quarter; past
 *  that the chart draws weeks. CUSTOM is two dates the operator picks. */
const WINDOWS = [
  { label: '7D', days: 7, said: 'in the last 7 days' },
  { label: '30D', days: 30, said: 'in the last 30 days' },
  { label: '90D', days: 90, said: 'in the last 90 days' },
  { label: '1Y', days: 365, said: 'in the last year' },
] as const;
const CUSTOM = 'CUSTOM';
type Preset = typeof WINDOWS[number]['label'] | typeof CUSTOM;
const shortDay = (iso: string) => iso.slice(5);

const STATES = [
  { key: 'active', label: 'Unacknowledged', tip: 'Nobody has acknowledged it yet' },
  { key: 'acknowledged', label: 'Acknowledged', tip: 'Somebody has it' },
  { key: 'cleared', label: 'Cleared', tip: 'Over; here for the record' },
];


/** How long a condition reads as NEW beside an open incident (docs/40 s5.5;
 *  the server's NEW_WINDOW_S). */
const NEW_MS = 15 * 60 * 1000;
/** A board row's name, in words an operator can act on. */
function boardName(i: AlarmBoardItem): string {
  if (i.kind === 'incident') return i.title ?? 'Incident';
  if (i.kind === 'unknown') return 'A cause no longer on record';
  // A broken link names both of its ends: device and port, each side.
  if (i.kind === 'link') {
    const end = (d?: string | null, p?: string | null) =>
      `${d ?? 'Unknown device'}${p ? ` ${p}` : ''}`;
    return `Link down: ${end(i.device_name, i.instance)} ↔ `
      + end(i.peer_device_name, i.peer_instance);
  }
  return `${i.device_name ?? 'Unknown device'}: ${humanise(i.alarm_type ?? 'condition')}`;
}
/** When a thing began, to the minute: an operator matches it to a log. */
const stamp = (iso: string) => new Date(iso).toLocaleString([], {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
/** How long it was open. One still open is counted to now. */
function lasted(i: AlarmBoardItem): string {
  if (!i.since) return '—';
  const end = i.ended ? Date.parse(i.ended) : i.open ? Date.now() : NaN;
  return Number.isNaN(end) ? '—' : duration(Math.max(0, (end - Date.parse(i.since)) / 1000));
}
/** Machines named on an incident row before the rest are counted. */
const MACHINES_SHOWN = 4;
const boardNew = (i: AlarmBoardItem, after?: string) => i.kind === 'alarm'
  && Boolean(after) && i.state === 'ACTIVE' && Boolean(i.since) && i.since! > after!
  && Date.now() - Date.parse(i.since!) < NEW_MS;

/** The live panel (docs/40 s5.6): every cause and every alarm that stands
 *  on its own, in one list, worst first. A cause - an incident, or an alarm
 *  with conditions folded beneath it - is one row that opens to its rooms
 *  and then its conditions; an independent alarm is a row of its own and
 *  opens to its detail. So a plant failure is two rows, and the UPS that
 *  failed for its own reasons during it is the third, not the 1,269th.
 *
 *  History is the same rows once they are over: when each began, how long it
 *  lasted and whether it has cleared, and an alarm that kept coming back is
 *  one row that says how often. */
function BoardTable({ board, loading, history, nothing, alarmsOnly, filtering, search, page,
                      pageSize, newAfter, expected, onPage, onSize, onOpen, onDownload }: {
  /** The panel's own read: its heading and menus count the same answer. */
  board: UseQueryResult<AlarmBoard>; loading: boolean; history: boolean;
  /** What to say when there is nothing at all. */
  nothing: string;
  alarmsOnly?: boolean; filtering: boolean; search: string;
  page: number; pageSize: number; newAfter?: string;
  /** See `AlarmPanel`. */
  expected?: number;
  onPage: (page: number) => void; onSize: (size: number) => void;
  onOpen: (a: Alarm) => void; onDownload?: () => void;
}) {
  const { data, error } = board;
  const q = search.trim();
  const openAlarm = (id: string | null) => {
    if (id) void api.alarm(id).then(onOpen).catch(() => undefined);
  };
  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  // Rows cleared while the reader was on the last page: go to the one that is
  // last now.
  const past = Boolean(data) && !board.isPlaceholderData && page >= pageCount;
  useEffect(() => { if (past) onPage(pageCount - 1); }, [past, pageCount, onPage]);
  if (error) return <Notice tone="error">Could not load the {history ? 'history' : 'open conditions'}.</Notice>;
  // A counter that read zero has answered already; this read only checks it.
  if (total === 0 && (!loading || (!data && expected === 0))) {
    return <p className="muted">{q ? `Nothing matches “${search}”.`
      : filtering ? `Nothing ${history ? 'raised' : 'open'} matches these filters.`
      : nothing}</p>;
  }
  return (
    <>
      <div className="estate-scroll">
        <table className="estate-table board-table">
          <thead>
            <tr>
              {/* The row's own class and severity, first, as on the list a
                  row opens to: what kind of thing, and how urgent. An alarms
                  panel holds one class, so it has no column for it. */}
              {!alarmsOnly && <th>Class</th>}
              <th>Severity</th>
              <th>Cause or condition</th>
              <th>Site</th>
              <th>Where</th>
              <th>Device</th>
              {/* What a row holds, not how many jobs it is: a row is answered
                  once, and "261 alarms" under a plain heading read as 261. */}
              <th className="num" title="Alarms inside the row. The row itself is answered once.">Alarms inside</th>
              {!alarmsOnly && <th className="num" title="Alerts inside the row: they need attention, not now.">Alerts inside</th>}
              {history
                ? <><th className="mid">Started</th><th className="mid">Lasted</th><th>Status</th></>
                : <th className="mid">Since</th>}
            </tr>
          </thead>
          <tbody>
            {loading ? <SkeletonRows rows={items.length || (history ? 10 : expected ?? 0)}
                                     cols={(alarmsOnly ? 7 : 9) + (history ? 2 : 0)} /> : items.map((i, at) => {
              // Two rows of history can open one alarm, so the place is in it.
              const k = `${i.kind}:${i.key ?? 'none'}:${at}`;
              // A broken link is one condition with two ends: flat, like an alarm.
              // An incident has its own page, which says everything: its row
              // links there and does not open.
              const isIncident = i.kind === 'incident' && Boolean(i.key);
              const isCause = i.kind !== 'alarm' && i.kind !== 'link' && !isIncident;
              // No row opens. A device cause's name opens its alarm, whose
              // Cause section lists what it explains; once it is an incident
              // the incident page does.
              const name = boardName(i);
              // What must be answered, and what is only worth knowing: two
              // figures, never added. An alarms panel holds no alerts.
              const alerts = i.n - i.alarms;
              return (
                  <tr key={k} className={(i.worst === 'CRITICAL' ? 'lead-critical' : 'lead-warn')
                                 + (isCause ? ' is-cause' : ' is-alone')}>
                    {!alarmsOnly && (
                      <td>
                        <span className={`cls-pill ${i.class === 'alert' ? 'alert' : 'alarm'}`}>
                          {i.class === 'alert' ? 'ALERT' : 'ALARM'}
                        </span>
                      </td>
                    )}
                    <td><StatusChip status={i.worst} /></td>
                    <td>
                      {isIncident ? (
                        <>
                          <Link className="name-cell as-link" to={`/incidents/${i.key}`}
                                title={`${name} - open the incident`}>
                            <span className="n">{name}</span>
                          </Link>
                          {/* Recovery is a state, said here; the severity
                              beside it stays the event's own until it closes. */}
                          <span className="cause-sub">
                            {i.open !== false && i.recovering_since
                              ? `Incident · recovering since ${new Date(i.recovering_since).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`
                                + (i.open_n != null ? ` · ${i.open_n.toLocaleString()} ${i.open_n === 1 ? 'condition' : 'conditions'} still open` : '')
                              : `Incident · ${i.devices.toLocaleString()} device${i.devices === 1 ? '' : 's'} affected`}
                          </span>
                        </>
                      ) : (
                        <button className="name-cell as-link"
                                onClick={() => openAlarm(i.key)}
                                title={`${name} - open the full condition`}>
                          {boardNew(i, newAfter) && <span className="new-mark">NEW</span>}
                          <span className="n">{name}</span>
                        </button>
                      )}
                      {/* One row however often it came back. The row speaks for
                          the last time; this says how many there were. */}
                      {history && !isIncident && (i.times ?? 1) > 1 && (
                        <span className="cause-sub">
                          {`${i.times!.toLocaleString()} times`}
                          {i.first_at ? ` · first ${stamp(i.first_at)}` : ''}
                        </span>
                      )}
                    </td>
                    <td className="muted">{i.site_code ?? '—'}</td>
                    <td className="muted">
                      {isIncident || (isCause && !(history && i.rooms === 1))
                        ? `${i.rooms} room${i.rooms === 1 ? '' : 's'}`
                        : i.kind === 'link' && i.rooms > 1 ? `${i.rooms} rooms`
                        : i.room_name ?? '—'}
                    </td>
                    <td>
                      {/* An incident names the machines that failed, the
                          anchor first: three chillers down is three names,
                          not a dash beside a title that says "2 more". */}
                      {i.kind === 'incident' && i.machines?.length
                        ? <span className="board-machines">
                            {i.machines.slice(0, MACHINES_SHOWN).map((m, n) => (
                              <Fragment key={m.id}>
                                {n > 0 && <span className="muted">, </span>}
                                <Link to={`/devices/${m.id}`}>{m.name}</Link>
                              </Fragment>
                            ))}
                            {i.machines.length > MACHINES_SHOWN && (
                              <span className="muted"
                                    title={i.machines.slice(MACHINES_SHOWN).map((m) => m.name).join(', ')}>
                                {' '}and {i.machines.length - MACHINES_SHOWN} more
                              </span>
                            )}
                          </span>
                        : i.kind !== 'incident' && i.device_id
                        ? <>
                            <Link to={`/devices/${i.device_id}`}>{i.device_name}</Link>
                            {i.kind === 'link' && i.peer_device_id && (
                              <>
                                <span className="muted"> ↔ </span>
                                <Link to={`/devices/${i.peer_device_id}`}>{i.peer_device_name}</Link>
                              </>
                            )}
                          </>
                        : <span className="dash">—</span>}
                    </td>
                    {/* Red is what must be answered: alarms that are open. Alerts,
                        and what is over, are only counted.
                        The same figures on every row: a single condition is one,
                        and one alarm or none. A word in a number column read as
                        a column that had broken. */}
                    <td className="num"><span className={`qty${i.alarms === 0 ? ' none' : i.open === false ? '' : ' alarm'}`}>{i.alarms.toLocaleString()}</span></td>
                    {!alarmsOnly && (
                      <td className="num"><span className={`qty${alerts === 0 ? ' none' : ''}`}>{alerts.toLocaleString()}</span></td>
                    )}
                    {history ? (
                      <>
                        <td className="mid muted" title={i.since ? new Date(i.since).toLocaleString() : undefined}>
                          {i.since ? stamp(i.since) : '—'}
                        </td>
                        <td className="mid muted">{lasted(i)}</td>
                        <td><span className={i.open ? 'warn' : 'muted'}>{i.open ? 'Open' : 'Cleared'}</span></td>
                      </>
                    ) : <td className="mid muted">{i.since ? relativeTime(i.since) : '—'}</td>}
                  </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="sheet-foot">
        <Pagination page={page + 1} pageSize={pageSize} shown={items.length}
                    total={total} hasNext={page < pageCount - 1}
                    noun={total === 1 ? 'row' : 'rows'}
                    onPage={(n) => onPage(n - 1)}
                    onSize={onSize} />
        {onDownload && (
          <button type="button" className="row-btn csv" onClick={onDownload}>DOWNLOAD CSV</button>
        )}
      </div>
    </>
  );
}

/** What operators have shelved, under the live list.
 *
 *  A shelved alarm is real and still true; it is off the console because
 *  somebody said it cannot be acted on yet. ISA-18.2 lets that happen only
 *  if the alarm stays listed somewhere with who shelved it, why, and when
 *  it returns - otherwise shelving is a way to lose an alarm. Closed by
 *  default: it is a list to check at handover, not one to triage from. */
function ShelvedList({ onOpen }: { onOpen: (a: Alarm) => void }) {
  const { data } = useQuery({
    queryKey: ['alarms', 'shelved'],
    queryFn: api.shelvedAlarms,
    refetchInterval: 30_000,
  });
  const items = data?.items ?? [];
  if (!items.length) return null;
  return (
    <details className="shelved-list">
      <summary>
        {items.length} shelved by an operator
        <span className="muted"> · off the console until the time shown, still true</span>
      </summary>
      <div className="estate-scroll">
        <table className="estate-table">
          <thead>
            <tr>
              <th>Severity</th><th>Condition</th><th>Site</th>
              <th>Returns</th><th>Shelved by</th><th>Reason</th>
            </tr>
          </thead>
          <tbody>
            {items.map((a) => (
              <tr key={a.id}>
                <td><StatusChip status={a.severity} /></td>
                <td>
                  <button className="name-cell as-link" onClick={() => onOpen(a)}
                          title="Open the full condition">
                    <span className="n">{a.device_name ?? 'Platform'}: {humanise(a.alarm_type)}</span>
                  </button>
                </td>
                <td className="muted">{a.datacenter_code ?? '—'}</td>
                <td className="muted">
                  {a.shelved_until ? new Date(a.shelved_until).toLocaleString([], {
                    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'}
                </td>
                <td className="muted">{a.shelved_by ?? '—'}</td>
                <td className="muted">{a.shelve_note ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

/** A facet row: the same population the rows total, split one way - and
 *  pressed, a filter on it.
 *
 *  The form is the segmented control every other filter in the product
 *  wears (the asset trends' ranges, the scope tabs): one strip, hairline-
 *  divided, pressed cells filled with the accent underline. An ALL cell
 *  leads it and is the pressed one when nothing else is - so the strip
 *  always shows a state, and clearing is a click on the cell that says so
 *  rather than a link somewhere else. Severity rides as a dot inside the
 *  cell, not as the cell's colour: the control's colour says "pressed",
 *  the dot says "critical", and neither has to be read from the other.
 *
 *  A menu's counts are under the OTHER menus and never its own, so a pressed
 *  value can be compared with its neighbours and un-pressed. Values in one
 *  menu combine as OR, the menus as AND, and the server does the arithmetic.
 *  A count is the rows the value leaves. */
function FacetMenu({ id, label, entries, on, onToggle, onClear, tip, hue, parts = true, open, onOpen }: {
  id: string; label: string; entries: { key: string; label: string; n: number }[];
  on: string[]; onToggle: (key: string) => void; onClear: () => void;
  /** What a value means, on hover - the taxonomy's own words. */
  tip?: (key: string) => string | undefined;
  /** Whether a value carries a severity dot. */
  hue?: boolean;
  /** Whether the values add up to something worth printing. */
  parts?: boolean;
  open: boolean; onOpen: (open: boolean) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const isOn = (e: { key: string }) =>
    on.some((k) => k.toLowerCase() === e.key.toLowerCase());
  // A pressed value stays listed even when the other menus have narrowed
  // it to nothing: a filter the reader cannot see is one they cannot lift.
  const shown = entries.filter((e) => e.n > 0 || isOn(e));
  const pressed = shown.filter(isOn);
  const total = shown.reduce((t, e) => t + e.n, 0);

  // Outside click or Escape closes the open menu. Escape is caught on the
  // way down so the sheet's own Escape does not take the whole panel with it.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.stopPropagation(); onOpen(false); }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [open, onOpen]);

  if (!shown.length) return null;
  // What the button says: the values pressed, or All. Three or more are
  // counted rather than listed, or the bar would wrap on a bad day.
  const summary = pressed.length === 0 ? 'All'
    : pressed.length <= 2 ? pressed.map((e) => e.label).join(', ')
      : `${pressed.length} picked`;
  return (
    <div className={`facet-menu${pressed.length ? ' on' : ''}`} ref={ref}>
      <button type="button" aria-haspopup="true" aria-expanded={open}
              aria-controls={id} onClick={() => onOpen(!open)}>
        <span className="fm-label">{label}</span>
        <span className="fm-value">{summary}</span>
        <span className="fm-caret" aria-hidden />
      </button>
      {open && (
        <div className="facet-pop" id={id} role="group" aria-label={`${label} filter`}>
          <div className="fp-head">
            <span>{label}{parts && <b>{total.toLocaleString()}</b>}</span>
            {pressed.length > 0 && (
              <button type="button" className="fp-clear" onClick={onClear}>Clear</button>
            )}
          </div>
          <ul className="fp-list">
            {shown.map((e) => (
              <li key={e.key}>
                <label className={isOn(e) ? 'on' : ''} title={tip?.(e.key)}>
                  <input type="checkbox" checked={isOn(e)}
                         onChange={() => onToggle(e.key)} />
                  {hue && <i className={`sw ${e.key}`} aria-hidden />}
                  <span className="fp-name">{e.label}</span>
                  <b>{e.n.toLocaleString()}</b>
                </label>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** The rows as a file, every one the filters leave and not just the page. */
function toCsv(items: AlarmBoardItem[], alarmsOnly: boolean) {
  const cell = (v: unknown) => {
    let s = String(v ?? '');
    // A name that begins like a formula is run as one by a spreadsheet.
    if (/^[=+@-]/.test(s)) s = `'${s}`;
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const head = [...(alarmsOnly ? [] : ['Class']), 'Severity', 'Cause or condition', 'Site',
                'Room', 'Rooms', 'Device', 'Alarms inside', ...(alarmsOnly ? [] : ['Alerts inside']),
                'Times', 'First started', 'Started', 'Ended', 'Status'];
  return [head, ...items.map((i) => [
    ...(alarmsOnly ? [] : [i.class]), i.worst, boardName(i), i.site_code,
    i.rooms > 1 ? '' : i.room_name, i.rooms,
    i.machines?.length ? i.machines.map((m) => m.name).join('; ') : i.device_name,
    i.alarms, ...(alarmsOnly ? [] : [i.n - i.alarms]),
    i.times ?? 1, i.first_at, i.since, i.ended, i.open ? 'Open' : 'Cleared',
  ])].map((r) => r.map(cell).join(',')).join('\n');
}

/** Rows asked for at once when the whole list is wanted: the server's cap. */
const CSV_PAGE = 5000;

export interface PanelScope { kind: 'site' | 'room'; id: string; label: string }

export function AlarmPanel({ categories, title, scope, alarmsOnly, newAfter, expected, onClose }: {
  categories: AlarmCategory[]; title: string; scope?: PanelScope;
  /** Opened from ALARMS or an ALM cell: the panel is about what must be
   *  answered, so the rows that can wait and the alert column are not in it. */
  alarmsOnly?: boolean;
  /** Opened from the rail's NEW line: mark what began after this. */
  newAfter?: string;
  /** What the counter that opened this read. Zero is said at once rather than
   *  behind a skeleton; anything else is how many rows the skeleton draws. The
   *  panel still asks, and what it is told wins. */
  expected?: number;
  onClose: () => void;
}) {
  const [search, setSearch] = useState('');
  const [tab, setTab] = useState<Tab>('live');
  const [pageSize, setPageSize] = useState(25);
  const [page, setPage] = useState(0);
  // The whole panel's trend - the estate's, or the site's or room's the
  // panel was opened on.
  const [overallTrend, setOverallTrend] = useState(false);
  // The pressed chips. Reset with the tab, like every other expansion:
  // a filter chosen against the open population is not one the history
  // was asked for.
  const [facets, setFacets] = useState<Facets>(NO_FACETS);
  // Which filter menu is open, if any. One at a time.
  const [openFacet, setOpenFacet] = useState<keyof Facets | null>(null);
  // The condition somebody clicked: its detail belongs on top of the list it
  // was found in rather than on a page that replaces it.
  const [openAlarm, setOpenAlarm] = useState<Alarm | null>(null);
  const [saving, setSaving] = useState(false);
  const [csvFailed, setCsvFailed] = useState(false);
  const filtering = facetsActive(facets);
  const history = tab === 'history';
  // The history window: one for the tab, read by the rows, the chips, the
  // lists under the rows and every trend chart. Presets end today; CUSTOM
  // is two dates. The live tab has no window - what is open is what is
  // open, whenever it started.
  const [preset, setPreset] = useState<Preset>('30D');
  const [since, setSince] = useState(() => {
    const d = new Date(); d.setDate(d.getDate() - 29); return isoDay(d);
  });
  const [until, setUntil] = useState(() => isoDay(new Date()));
  const custom = preset === CUSTOM;
  const spanDays = daysBetween(since, until);
  const windowOk = !custom || (spanDays >= 1 && spanDays <= MAX_DAYS);
  const win: TrendWindow | undefined = !history ? undefined
    : custom ? { since, until }
      : (() => {
          const w = WINDOWS.find((x) => x.label === preset) ?? WINDOWS[1];
          const d = new Date(); d.setDate(d.getDate() - (w.days - 1));
          return { since: isoDay(d), until: isoDay(new Date()) };
        })();
  const said = !history ? ''
    : custom ? `from ${shortDay(since)} to ${shortDay(until)}`
      : (WINDOWS.find((x) => x.label === preset) ?? WINDOWS[1]).said;
  // A window the server would refuse is not asked; the bar says why.
  const askable = !history || windowOk;
  // The live rows refresh while the panel is up. History is a closed
  // population and refreshes only when the window or a filter changes.
  const refresh = history ? false : 30_000;
  // And they refresh the moment an alarm is raised or cleared anywhere, the
  // way the tile that opened this panel does: the socket is the doorbell,
  // the database is still the count, and the 30 s poll is the safety net
  // for a frame that never arrived. Live tab only - history is a closed
  // population, and refetching it on every raise would be work for nothing.
  useTopics(history ? [] : ['alarms']);
  // The board's rows and the shelved list with them: they were left to the
  // poll, so a shelf running out put the headline, the list and the shelf
  // line out of step with each other for up to half a minute.
  useInvalidateOn(history ? [] : ALARM_EVENTS,
                  [['alarm-board'], ['alarms', 'shelved']]);

  // Escape closes. A surface that covers the page and can only be dismissed
  // with the mouse traps a keyboard user.
  useEffect(() => {
    // Not while a maximized chart is up: that Escape is the modal's, and
    // taking the sheet down with it would drop two layers on one key.
    const onKey = (e: KeyboardEvent) => {
      // Nor while a condition is open on top, for the same reason.
      if (e.key === 'Escape' && !maxOpen() && !openAlarm) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, openAlarm]);

  // One read says the rows, the heading over them and the count beside each
  // menu value. The menus used to count conditions from another read, so a
  // panel of one incident was headed 499 and offered 216 criticals.
  const term = search.trim();
  const at = scope
    ? (scope.kind === 'site' ? { site: scope.id } : { room: scope.id }) : undefined;
  const boardQ = useQuery({
    queryKey: ['alarm-board', tab, win?.since ?? '', win?.until ?? '', ...categories,
               scope?.kind ?? '', scope?.id ?? '', alarmsOnly ? 'alarms' : '',
               ...facetKey(facets), term, page, pageSize],
    queryFn: () => api.alarmBoard(categories, facets, at, Boolean(alarmsOnly), term,
                                  pageSize, page * pageSize, win),
    enabled: askable,
    refetchInterval: refresh,
    placeholderData: keepPreviousData,
  });
  const { data, error } = boardQ;
  const switching = useSwitching(boardQ);

  const { data: taxonomy } = useQuery<AlarmTaxonomy>({
    queryKey: ['alarm-taxonomy'],
    queryFn: api.alarmTaxonomy,
    staleTime: Infinity,
  });


  const conditionLabel = (key: string) =>
    taxonomy?.conditions.find((c) => c.key === key)?.label
      ?? key.replace(/_/g, ' ').replace(/^./, (ch) => ch.toUpperCase());
  const unlocated = data?.unlocated ?? 0;
  const quiet = !history && !data && !error && expected === 0;
  const narrowing = filtering || term !== '';
  // One menu per axis. Severity keys travel upper-cased, as the API spells
  // them; everything else as the response keyed it.
  const menu = (row: keyof Facets, label: string,
                entries: { key: string; label: string; n: number }[],
                tip?: (key: string) => string | undefined, hue?: boolean, parts?: boolean) => (
    <FacetMenu id={`facet-${row}`} label={label} entries={entries} hue={hue} parts={parts}
               on={facets[row]}
               onToggle={(k) => toggleFacet(row, row === 'severity' ? k.toUpperCase() : k)}
               onClear={() => clearFacet(row)}
               tip={tip}
               open={openFacet === row}
               onOpen={(o) => setOpenFacet(o ? row : null)} />
  );

  // What a menu offers: rows, as the board counted them.
  const boardMenu = (row: keyof AlarmBoard['facets'],
                     labelOf: (key: string, label?: string | null) => string) => {
    const found = data?.facets[row] ?? [];
    const gone = facets[row].filter((k) => !found.some((e) => e.key === k));
    return [...found.map((e) => ({ key: e.key, label: labelOf(e.key, e.label), n: e.n })),
            ...gone.map((key) => ({ key, label: labelOf(key), n: 0 }))];
  };
  const boardSeverity = [...SEVERITIES, 'info'].map((key) => ({
    key, label: key.toUpperCase(),
    n: data?.facets.severity.find((e) => e.key === key.toUpperCase())?.n ?? 0,
  }));
  const boardStates = boardMenu('state', (key) =>
    STATES.find((s) => s.key === key.toLowerCase())?.label ?? key);

  function toggleFacet(row: keyof Facets, key: string) {
    setFacets((f) => {
      const cur = f[row];
      const next = cur.includes(key) ? cur.filter((k) => k !== key) : [...cur, key];
      return { ...f, [row]: next };
    });
    setPage(0);
  }
  function clearFacet(row: keyof Facets) {
    setFacets((f) => ({ ...f, [row]: [] }));
    setPage(0);
  }

  // Every category at once. Concatenating seven definitions produced a
  // paragraph nobody would read and pushed the table below the fold; one
  // sentence says the same thing.
  const everything = categories.length > 2;
  const definitions = (taxonomy?.categories ?? []).filter(
    (c) => categories.includes(c.key));
  const where = scope ? `in ${scope.label}` : 'on the estate';
  const blurb = history
    ? `Everything ${where} raised in this domain ${said}, open and `
      + 'cleared alike, newest first. Alarms that share a cause are one row, '
      + 'and so is one that kept coming back.'
    : everything
      ? `Every open alarm ${where}, `
        + 'worst first. Alarms that share a cause are one row.'
      : definitions.map((c) => c.description).join(' ');

  // Switching populations lifts the filters: they were chosen among what the
  // other tab holds.
  function switchTab(next: Tab) {
    if (next === tab) return;
    setTab(next);
    setOverallTrend(false);
    setFacets(NO_FACETS);
    setOpenFacet(null);
    setPage(0);
  }

  async function download() {
    setSaving(true);
    setCsvFailed(false);
    try {
      const all: AlarmBoardItem[] = [];
      for (let n = 0; ; n += CSV_PAGE) {
        const got = await api.alarmBoard(categories, facets, at, Boolean(alarmsOnly), term,
                                         CSV_PAGE, n, win);
        all.push(...got.items);
        if (!got.items.length || all.length >= got.total) break;
      }
      const url = URL.createObjectURL(new Blob([toCsv(all, Boolean(alarmsOnly))], { type: 'text/csv' }));
      const a = document.createElement('a');
      a.href = url;
      const site = scope ? `-${scope.label}` : '';
      a.download = `${title}${site}-alarms-${tab}`
        .toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') + '.csv';
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      setCsvFailed(true);
    } finally {
      setSaving(false);
    }
  }

  // The all-alarms panel takes the warning triangle, not the first category's
  // glyph - a bolt over a list that is mostly visibility rows would be a lie
  // told in an icon.
  const meta = everything
    ? { tone: 'alarms', glyph: 'alarms' as const }
    : metaFor(categories[0]);

  return (
    <div className="sheet-scrim" role="dialog" aria-modal="true"
         aria-label={`${title} alarms`}
         onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <section className="sheet">
        <header className="sheet-head">
          <div>
            <h2>
              <span className={`cat-${meta.tone}`} style={{ display: 'inline-flex' }}>
                <CategoryGlyph kind={meta.glyph} size={20} />
              </span>
              {title}{scope ? ` in ${scope.label}` : ''}:
              <span className="count"> {quiet ? 0 : switching ? <LineSkeleton width={28} />
                : data ? data.total.toLocaleString() : '—'}</span>
              {/* Filtered, the headline says what it is a share of; the menus
                  below say which share. */}
              {data && narrowing && !switching && (
                <span className="of-which filtered">
                  of {data.all_rows.toLocaleString()} · filtered
                </span>
              )}
              {/* The rows are causes; this is how much is under them. */}
              {data && data.all_rows > 0 && !narrowing && !switching && !(alarmsOnly && !history) && (
                <span className={`of-which${data.alarms > 0 && !history ? '' : ' filtered'}`}>
                  {`${data.alarms.toLocaleString()} alarm${data.alarms === 1 ? '' : 's'}`
                   + (alarmsOnly ? ''
                     : `, ${data.alerts.toLocaleString()} alert${data.alerts === 1 ? '' : 's'}`)
                   + ' inside'}
                </span>
              )}
            </h2>
            {blurb && <p>{blurb}</p>}
          </div>
          <button className="close" onClick={onClose} aria-label="Close">✕</button>
        </header>

        <div className="sheet-body">
          {/* Two populations: what is open now, and what has been raised. The
              trend lives in the history, where "is this normal" is asked. */}
          <div className="panel-tabs" role="tablist" aria-label="Panel view">
            <button role="tab" aria-selected={tab === 'live'}
                    className={tab === 'live' ? 'active' : ''}
                    onClick={() => switchTab('live')}>Live</button>
            <button role="tab" aria-selected={tab === 'history'}
                    className={tab === 'history' ? 'active' : ''}
                    onClick={() => switchTab('history')}>History</button>
            {history && (
              <button className={`trend-toggle ${overallTrend ? 'on' : ''}`}
                      onClick={() => setOverallTrend((v) => !v)}
                      aria-pressed={overallTrend}
                      title="Raised over time, in this window">
                <TrendGlyph />
                <span>Trend</span>
              </button>
            )}
          </div>

          {history && overallTrend && (
            <div className="panel-trend">
              <AlarmTrend categories={categories} scope={scope} window={win}
                          facets={alarmsOnly ? { ...facets, response_class: ['alarm'] }
                            : filtering ? facets : undefined} />
            </div>
          )}

          {/* One line: a menu per axis with what is pressed written on its
              button, Clear all once anything is, and the search at the end. */}
            <div className="facet-bar">
              {history && (
                <div className="facet-window">
                  <Seg value={preset} label="How far back"
                       options={[...WINDOWS.map((w) => ({ key: w.label as Preset, label: w.label })),
                                 { key: CUSTOM as Preset, label: CUSTOM }]}
                       onChange={(k) => { setPreset(k); setPage(0); }} />
                  {custom && (
                    <>
                      <label>From <input type="date" value={since} max={until}
                                         onChange={(e) => { setSince(e.target.value); setPage(0); }} /></label>
                      <label>To <input type="date" value={until} min={since}
                                       max={isoDay(new Date())}
                                       onChange={(e) => { setUntil(e.target.value); setPage(0); }} /></label>
                      {!windowOk && (
                        <span className="why">
                          {spanDays < 1 ? 'The end is before the start.' : `At most ${MAX_DAYS} days.`}
                        </span>
                      )}
                    </>
                  )}
                </div>
              )}
              <span className="facet-label">Filter</span>
              {/* What the rows are, then what is under them. How a thing was
                  found does not help answer it, so that is history's. Whether it
                  is handled is a choice only once the rows differ. */}
              {menu('severity', 'Severity', boardSeverity, (k) => `Only rows marked ${k}`, true)}
              {!alarmsOnly && menu('response_class', 'Class', boardMenu('response_class', (key) =>
                taxonomy?.response_classes.find((x) => x.key === key)?.label ?? key),
                (key) => taxonomy?.response_classes.find((x) => x.key === key)?.description)}
              {(boardStates.length > 1 || facets.state.length > 0)
                && menu('state', history ? 'Status' : 'Handled', boardStates,
                        (key) => STATES.find((s) => s.key === key.toLowerCase())?.tip)}
              {history && menu('detection', 'Found by', boardMenu('detection', (key) =>
                taxonomy?.detections.find((d) => d.key === key)?.label ?? key),
                (key) => taxonomy?.detections.find((d) => d.key === key)?.description, false, false)}
              {menu('device_type', 'Device', boardMenu('device_type',
                (key, label) => label ?? humanise(key)), undefined, false, false)}
              {menu('alarm_type', 'Condition', boardMenu('alarm_type', conditionLabel),
                    (key) => taxonomy?.conditions.find((x) => x.key === key)?.detail,
                    false, false)}
              {filtering && (
                <button type="button" className="facet-clear-all"
                        onClick={() => { setFacets(NO_FACETS); setPage(0); }}>
                  Clear all
                </button>
              )}
              <label className="search">
                <span className="glass" aria-hidden />
                <input value={search} placeholder="SEARCH"
                       aria-label="Search causes, devices and rooms"
                       onChange={(e) => { setSearch(e.target.value); setPage(0); }} />
              </label>
            </div>

          {csvFailed && <Notice tone="error">Could not read the whole list for the file.</Notice>}
          {askable && (
            <BoardTable board={boardQ} loading={switching} history={history}
                        nothing={history
                          ? `Nothing has been raised here ${said}.`
                          : 'Nothing open here. Cleared conditions are under History.'}
                        alarmsOnly={alarmsOnly}
                        filtering={filtering} search={search} page={page} pageSize={pageSize}
                        newAfter={history ? undefined : newAfter}
                        expected={history ? undefined : expected} onPage={setPage}
                        onSize={(n) => { setPageSize(n); setPage(0); }}
                        onOpen={setOpenAlarm}
                        onDownload={history && !saving ? () => void download() : undefined} />
          )}
          {!history && <ShelvedList onOpen={setOpenAlarm} />}

          {unlocated > 0 && !switching && (
            <p className="muted small" style={{ marginTop: 14 }}>
              Not counted above: {unlocated} condition{unlocated === 1 ? '' : 's'}
              {' '}in the monitoring itself. {unlocated === 1 ? 'It hangs' : 'They hang'}
              {' '}off the pipeline rather than off a device on a floor, so
              {unlocated === 1 ? ' it has' : ' they have'} no room, no site and no
              row here — the MONITORING badge carries
              {unlocated === 1 ? ' it' : ' them'}.{' '}
              <Link to="/platform">Platform health →</Link>
            </p>
          )}
        </div>
      </section>
      {openAlarm && (
        <AlarmDetailModal alarm={openAlarm}
                          onClose={() => setOpenAlarm(null)}
                          onOpenAlarm={(id) => { api.alarm(id).then(setOpenAlarm).catch(() => undefined); }} />
      )}
    </div>
  );
}
