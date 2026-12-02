import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  api, atLeast, type AnomalyIncidentAlarm, type AnomalyIncidentDetail, type HistoryOut, type Series,
} from '../../api/client';
import { StatusChip } from '../../components/StatusChip';
import { Seg } from '../../components/estate';
import { TicketChip } from '../alarms/TicketChip';
import { CategoryGlyph } from '../../components/CategoryGlyph';
import { ActionGlyph } from '../../components/ActionGlyph';
import { toCss } from '../../lib/zoom';
import { Notice } from '../../components/Notice';
import { RecordNotFound, isNotFound, isUuid } from '../../components/PageState';
import { TimeChart, type ChartMark } from '../../components/TimeChart';
import { MaxGlyph, MaxModal } from '../../components/MaxModal';
import { usePaged } from '../../components/Pagination';
import { AlarmDetailModal } from '../alarms/AlarmDetail';
import { AssistantPanel } from '../assistant/AssistantPanel';
import { CoolingTrace } from '../devices/CoolingTrace';
import { humanise, relativeTime } from '../../lib/format';
import '../devices/devices.css';
import './incidents.css';

/** One incident, read the way a handover reads it: what caused it, what it
 *  reached, is it over. Those three stand above the fold as sections, with
 *  the timeline beside them as the spine. The heavy lists - every alarm,
 *  the findings, the record - are tabs below, because they are reference,
 *  not the story. The alarm modal stays what it is: one device saying one
 *  thing; it opens here with ?alarm= so the reader never leaves the page. */

/** Which part of a device a condition is on, as a reader would say it. A
 *  device's point name ("Alarm_HighPressure") is the condition again in the
 *  device's spelling, and is left out; a number is a sensor, an outlet or a
 *  port and is kept. */
function part(instance?: string | null): string {
  const i = (instance ?? '').trim();
  if (!i || /^alarm[_ ]/i.test(i) || /^[A-Za-z]+_[A-Za-z_]+$/.test(i)) return '';
  return /^\d+$/.test(i) ? ` · no. ${i}` : ` · ${i}`;
}

const TABS = [
  { id: 'alarms', label: 'Conditions' },
  { id: 'findings', label: 'Anomalies' },
  { id: 'record', label: 'Record' },
] as const;
type Tab = typeof TABS[number]['id'];
const isTab = (s: string | null): s is Tab => TABS.some((t) => t.id === s);

const SEV_RANK: Record<string, number> = { CRITICAL: 0, MAJOR: 1, MINOR: 2, WARNING: 3, INFO: 4 };
const sevClass = (s?: string | null) => {
  const w = (s ?? '').toLowerCase();
  return w === 'critical' || w === 'major' ? w : w === 'minor' || w === 'warning' ? 'warn' : '';
};
const sevWord = (s?: string | null) => (s ?? 'info').toLowerCase();

/** The cause's domain in the words the home rail uses. */
const CAUSE: Record<string, { glyph: 'cooling' | 'power'; word: string }> = {
  power: { glyph: 'power', word: 'power' },
  plant: { glyph: 'cooling', word: 'cooling plant' },
  loop: { glyph: 'cooling', word: 'cooling loop' },
  unit: { glyph: 'cooling', word: 'cooling unit' },
  zone: { glyph: 'cooling', word: 'airflow' },
  server: { glyph: 'cooling', word: 'equipment' },
  room: { glyph: 'cooling', word: 'airflow' },
};

/** The one reading that says whether the root is doing its job, by class.
 *  A chiller is its chilled-water supply, a CRAH its supply air, a UPS its
 *  load, a PDU its current. Unknown classes fall back to intake air. */
function rootMetrics(deviceType: string | null | undefined): string[] {
  const t = (deviceType ?? '').toLowerCase();
  if (t.includes('chiller') || t.includes('cdu')) return ['water_supply_temp', 'water_return_temp', 'water_setpoint_temp'];
  if (t.includes('crah') || t.includes('crac') || t.includes('ahu')) return ['supply_air_temp', 'return_air_temp'];
  if (t.includes('ups')) return ['load_pct'];
  if (t.includes('pdu') || t.includes('rpp') || t.includes('panel')) return ['current'];
  if (t.includes('pump')) return ['water_flow'];
  return ['inlet_temperature', 'ambient_temperature'];
}

const BUCKET_MS: Record<string, number> = {
  raw: 60_000, '1m': 60_000, '5m': 300_000, '1h': 3600_000, '1d': 86400_000,
};
const ms = (iso: string | null | undefined) => (iso ? new Date(iso).getTime() : NaN);

function duration(fromMs: number, toMs: number): string {
  const s = Math.max(0, Math.round((toMs - fromMs) / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} h ${m - h * 60} min`;
  const d = Math.floor(h / 24);
  return `${d} d ${h - d * 24} h`;
}

function clock(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
}
function dayOf(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { day: '2-digit', month: 'short' });
}
function stamp(iso: string | null | undefined): string {
  if (!iso) return '—';
  return `${dayOf(iso)} ${clock(iso)}`;
}

// ------------------------------------------------------------------ page

export function IncidentPage() {
  const { id = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const tab: Tab = isTab(params.get('tab')) ? (params.get('tab') as Tab) : 'alarms';
  const goTab = (t: Tab) => {
    const next = new URLSearchParams(params);
    if (t === 'alarms') next.delete('tab'); else next.set('tab', t);
    setParams(next, { replace: true });
  };

  const q = useQuery<AnomalyIncidentDetail>({
    queryKey: ['anomaly-incident', id],
    queryFn: () => api.anomalyIncident(id),
    enabled: Boolean(id),
    refetchInterval: (query) => (query.state.data?.state === 'open' ? 30_000 : false),
    retry: false,
  });
  // Asked for with the record, not after it. Both need only what the address
  // already holds, and both used to wait for the record to land before they
  // were even requested: the page painted, then the button and the card
  // arrived a round trip later. The components that show them read the same
  // keys, so each is still one request.
  useQuery({ queryKey: ['llm-status'], queryFn: api.llmStatus, staleTime: 60_000, retry: false });
  useQuery({
    queryKey: ['incident-impact', id],
    queryFn: () => api.incidentImpact(id),
    enabled: isUuid(id), staleTime: IMPACT_STALE_MS, retry: false,
  });

  // The alarm modal, in place: ?alarm=<id> opens it over this page, and
  // its own "cause" / "explains" links swap the id rather than navigating.
  const linkedAlarmId = params.get('alarm');
  const linkedAlarm = useQuery({
    queryKey: ['alarm', linkedAlarmId],
    queryFn: () => api.alarm(linkedAlarmId!),
    enabled: Boolean(linkedAlarmId),
  });
  const openAlarm = (alarmId: string) =>
    setParams((p) => { p.set('alarm', alarmId); return p; }, { replace: true });
  const closeAlarm = () =>
    setParams((p) => { p.delete('alarm'); return p; }, { replace: true });

  const qc = useQueryClient();
  const ack = useMutation({
    mutationFn: () => api.acknowledgeAlarm(q.data!.ack!.alarm_id),
    onSuccess: () => {
      for (const key of [['anomaly-incident'], ['alarms'], ['alarm'], ['estate-alarms'], ['alarm-board']]) {
        qc.invalidateQueries({ queryKey: key });
      }
    },
  });

  if (!isUuid(id) || isNotFound(q.error)) {
    return (
      <div className="dv-page">
        <RecordNotFound kind="incident" id={id} listTo="/incidents" listLabel="All incidents" />
      </div>
    );
  }
  if (q.isLoading) return <IncidentSkeleton />;
  if (q.isError) {
    return (
      <div className="dv-page">
        <Notice tone="error" heading="The incident could not be read">
          {String(q.error)}{' '}<Link to="/incidents">All incidents</Link>
        </Notice>
      </div>
    );
  }
  if (!q.data) return null;
  const inc = q.data;
  const open = inc.state === 'open';
  const worst = (inc.evidence.peak ?? inc.evidence.worst) ?? (open ? 'INFO' : null);
  const cause = CAUSE[inc.tier] ?? CAUSE.unit;
  const root = inc.alarms.find((a) => a.role === 'root') ?? null;
  const peers = inc.alarms.filter((a) => a.role === 'peer');
  const rooms = [...(inc.evidence.by_room ?? [])]
    .sort((a, b) => (SEV_RANK[a.worst] ?? 9) - (SEV_RANK[b.worst] ?? 9) || b.alarms - a.alarms);
  const devices = new Set(inc.alarms.map((a) => a.device_id)).size;
  const folded = inc.evidence.folded ?? inc.alarms.filter((a) => a.role === 'folded').length;
  const acked = inc.ack?.state === 'ACKNOWLEDGED' || Boolean(inc.ack?.acknowledged_at);

  return (
    <div className="dv-page ip-page">
      {/* The trail is where the PAGE lives, not where the machine stands:
          an incident is one of the incidents, so Home, the list, this one.
          The site and room are facts about it and go in the subtitle. */}
      <nav className="dv-crumb" aria-label="Where this is">
        <Link to="/">Home</Link>
        <span aria-hidden>›</span><Link to="/incidents">Incidents</Link>
        <span aria-hidden>›</span><span>{inc.root_device_name ?? inc.room_name ?? 'This incident'}</span>
      </nav>

      <header className={`dv-head${open && worst ? ` sev-${sevWord(worst)}` : ''}`}>
        <div className="dv-title">
          {/* What an alarm summary owes its reader (ISA-18.2): how urgent,
              which class, and its state as two facts - has anybody taken it,
              and is it still happening. "Open" said neither. */}
          <div className="ip-tags">
            {worst && <StatusChip status={worst} />}
            <span className={`cls-pill ${inc.evidence.peak_class === 'alert' ? 'alert' : 'alarm'}`}>
              {inc.evidence.peak_class === 'alert' ? 'ALERT' : 'ALARM'}
            </span>
            {open && inc.ack && (
              <span className={`ip-fact${acked ? '' : ' is-waiting'}`}>
                {acked ? `Acknowledged${inc.ack.acknowledged_by ? ` by ${inc.ack.acknowledged_by}` : ''}` : 'Unacknowledged'}
              </span>
            )}
            <span className="ip-fact">
              {!open ? `Resolved ${stamp(inc.resolved_at)}`
                : inc.evidence.recovering_since
                  ? `Recovering since ${clock(inc.evidence.recovering_since).slice(0, 5)}`
                  : `Active for ${relativeTime(inc.opened_at).replace(/ ago$/, '')}`}
            </span>
          </div>
          <h2>{inc.title}</h2>
          <p className="subtitle">
            {inc.site_code && <span title={inc.site_name ?? undefined}>{inc.site_code}</span>}
            {inc.site_code && inc.room_id ? ' · ' : ''}
            {inc.room_id && <Link to={`/?room=${inc.room_id}`}>{inc.room_name}</Link>}
            {inc.site_code || inc.room_id ? ' · ' : ''}
            {cause.word}
            {' · opened '}{stamp(inc.opened_at)}
            {open
              ? <> · last activity {relativeTime(inc.last_activity_at)}</>
              : <> · resolved {stamp(inc.resolved_at)}</>}
          </p>
          <div className="dv-tools">
            {/* The answer first, then the ways out of the page. Acknowledging
                the incident is acknowledging the one alarm that stands for it. */}
            {open && inc.ack && !acked && atLeast('operator') && (
              <button type="button" className="dv-act ip-primary" disabled={ack.isPending}
                      onClick={() => ack.mutate()}>
                <ActionGlyph kind="check" />{ack.isPending ? 'Acknowledging…' : 'Acknowledge'}
              </button>
            )}
            {inc.ack && <span className="ad-actions ip-ticket"><TicketChip alarmId={inc.ack.alarm_id} /></span>}
            {inc.root_alarm_id && (
              <button type="button" className="dv-act" onClick={() => openAlarm(inc.root_alarm_id!)}>
                <ActionGlyph kind="open" />Cause alarm
              </button>
            )}
            {inc.root_device_id && (
              <Link className="dv-act" to={`/devices/${inc.root_device_id}`}>
                <ActionGlyph kind="open" />Cause device
              </Link>
            )}
            {inc.room_id && (
              <Link className="dv-act" to={`/floorplan?room=${inc.room_id}${inc.root_device_id ? `&device=${inc.root_device_id}` : ''}`}>
                <ActionGlyph kind="cube" />Room in 3D
              </Link>
            )}
            <CopyLink />
            {/* Where the rail puts "Ask assistant": last in the row, the
                one button that opens something beside the page. */}
            <span id="ip-assistant-slot" className="ip-assistant-slot" />
          </div>
        </div>
        <Band inc={inc} open={open} devices={devices} rooms={rooms.length} />
      </header>
      {ack.error && <Notice tone="error">{String((ack.error as Error).message)}</Notice>}

      <div className="ip-grid">
        <div className="dv-col">
          {/* In the column with the other cards, so it is their width and
              the rail starts level with it. */}
          <ShapeCard inc={inc} />
          <ResponseCard inc={inc} />
          <CauseCard inc={inc} root={root} peers={peers} folded={folded} onAlarm={openAlarm} />
          <ReachCard inc={inc} rooms={rooms} cause={cause.glyph} />
          <ImpactCard inc={inc} root={root} />
          <EvidenceCard inc={inc} root={root} />
        </div>
        <Rail inc={inc} root={root} onAlarm={openAlarm} />
      </div>

      <div className="dv-tabs" role="tablist" aria-label="Incident lists">
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" id={`ip-tab-${t.id}`}
                  aria-selected={tab === t.id} aria-controls="ip-panel" onClick={() => goTab(t.id)}>
            {t.label}
            {t.id === 'alarms' && <span className={`n${open && worst ? ` sev-${sevWord(worst)}` : ''}`}>{(inc.alarm_total ?? inc.alarms.length).toLocaleString()}</span>}
            {t.id === 'findings' && inc.findings.length > 0 && <span className="n">{inc.findings.length}</span>}
          </button>
        ))}
      </div>
      <div className="dv-tab" id="ip-panel" role="tabpanel" aria-labelledby={`ip-tab-${tab}`}>
        {tab === 'alarms' && <AlarmTable inc={inc} onAlarm={openAlarm} />}
        {tab === 'findings' && <FindingTable inc={inc} onAlarm={openAlarm} />}
        {tab === 'record' && <RecordCard inc={inc} />}
      </div>

      {linkedAlarmId && linkedAlarm.data && (
        <AlarmDetailModal alarm={linkedAlarm.data} onClose={closeAlarm} onOpenAlarm={openAlarm} />
      )}
      {linkedAlarmId && linkedAlarm.isError && (
        <Notice tone="warn">That alarm could not be found; the link may be old.</Notice>
      )}
    </div>
  );
}

// ------------------------------------------------------------- skeleton

/** The page before the record arrives: every section it will have, under
 *  its own heading, in its own place. The reader sees the whole page at
 *  once and each part fills in where it already stands. */
function IncidentSkeleton() {
  const lines = (n: number) => Array.from({ length: n }, (_, i) => (
    <p key={i} className="dv-skel">{i % 2 ? 'A second line about it' : 'The cause of the incident in one line'}</p>
  ));
  return (
    <div className="dv-page ip-page" aria-busy>
      <nav className="dv-crumb"><span className="dv-skel">Home › Incidents › a device</span></nav>
      <header className="dv-head">
        <div className="dv-title">
          <div className="ip-tags"><span className="dv-skel">CRITICAL ALARM Resolved</span></div>
          <h2><span className="dv-skel">An incident title of the usual length</span></h2>
          <p className="subtitle"><span className="dv-skel">critical · cooling plant · opened</span></p>
          <div className="dv-tools">
            {['Cause alarm', 'Cause device', 'Room in 3D', 'Copy link'].map((k) => (
              <span key={k} className="dv-act dv-skel">{k}</span>
            ))}
          </div>
        </div>
        <div className="dv-band">
          {['Duration', 'Alarms', 'Devices', 'Rooms'].map((k) => (
            <div key={k} className="dv-tile no-glyph"><b className="dv-skel">00</b><span>{k}</span></div>
          ))}
        </div>
      </header>
      <div className="ip-grid">
        <div className="dv-col">
          <section className="dv-card ip-shape-card ip-skel-card"><h3>Shape of the incident</h3><ChartSkeleton /></section>
          <section className="dv-card ip-skel-card"><h3>Response</h3>{lines(3)}</section>
          <section className="dv-card ip-skel-card"><h3>What failed</h3>{lines(3)}</section>
          <section className="dv-card ip-skel-card"><h3>Reach</h3>{lines(2)}</section>
          <section className="dv-card ip-skel-card"><h3>Impact on the air</h3><ChartSkeleton /></section>
          <section className="dv-card ip-skel-card"><h3>Evidence</h3><ChartSkeleton /></section>
        </div>
        <aside className="dv-card ip-rail"><h3>Timeline</h3>
          {[0, 1, 2, 3, 4, 5, 6, 7].map((n) => <p key={n} className="dv-skel">08:02:10 a device did a thing</p>)}
        </aside>
      </div>
      <div className="dv-tabs">
        {TABS.map((t) => <button key={t.id} type="button" disabled>{t.label}</button>)}
      </div>
      <div className="dv-tab">
        <section className="dv-card ip-skel-card">{lines(4)}</section>
      </div>
    </div>
  );
}

/** The correlator's roles, in the words of the person reading: what
 *  started it, what failed alongside, and what followed - shown on the
 *  console, or folded under the cause and off it. */
const ROLE_WORD: Record<string, string> = {
  root: 'cause', peer: 'failed with it', member: 'consequence', folded: 'consequence, folded',
  released: 'released', declared: '', restored: 'cause', action: 'operator', phase: '',
  finding: 'anomaly',
};

// ------------------------------------------------------------- response

/** What to do about it (ISA-18.2 alarm response), before anything else on
 *  the page: the consequence of waiting, the action, and the time there is.
 *  The cause's guidance, in draft until a site reviews it - and saying so. */
function ResponseCard({ inc }: { inc: AnomalyIncidentDetail }) {
  const g = inc.response;
  if (!g) return null;
  const within = g.respond_within_min;
  return (
    <section className="dv-card ip-response">
      {/* Over and done, it is what to do the next time, not an instruction. */}
      <h3>Response{inc.state !== 'open' && <span className="lead">for the next time this happens</span>}</h3>
      <dl className="ad-guide">
        <dt>If nothing is done</dt><dd>{g.consequence}</dd>
        <dt>What to do</dt><dd>{g.action}</dd>
        {within != null && inc.state === 'open' && (
          <>
            <dt>Respond within</dt>
            <dd><b>{within === 0 ? 'Now' : within < 60 ? `${within} min` : `${Math.round(within / 60)} h`}</b></dd>
          </>
        )}
      </dl>
      {!g.reviewed && (
        <p className="ip-hint">
          General guidance. Your site procedure comes first.
        </p>
      )}
    </section>
  );
}

// ----------------------------------------------------------------- band

function Band({ inc, open, devices, rooms }: {
  inc: AnomalyIncidentDetail; open: boolean; devices: number; rooms: number;
}) {
  const failed = inc.failed ?? [];
  const down = failed.filter((f) => f.down).length;
  const kinds = new Set(failed.map((f) => f.device_type));
  const kind = kinds.size === 1 ? humanise(failed[0].device_type).toLowerCase() : 'machine';
  // The duration ticks while the incident is open; a resolved one is a fact.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!open) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [open]);
  const end = open ? now : ms(inc.resolved_at);
  const worst = sevClass((inc.evidence.peak ?? inc.evidence.worst));
  return (
    <div className="dv-band">
      <div className={`dv-tile no-glyph${open && worst ? ` tone-${worst}` : ''}`}>
        <b>{duration(ms(inc.opened_at), end)}</b>
        <span>{open ? 'open for' : 'lasted'}</span>
      </div>
      {/* What failed, and how much of it still is. */}
      {failed.length > 0 && (
        <div className={`dv-tile no-glyph${open && down > 0 ? ' tone-critical' : ''}`}>
          <b>{open ? `${down} of ${failed.length}` : failed.length}</b>
          <span>{failed.length === 1 ? kind : `${kind}s`}{open ? ' still down' : ' failed'}</span>
        </div>
      )}
      {/* The alarm panel's two figures, never added: what must be answered,
          and what is only worth knowing. Open now, while it is open. */}
      {open && inc.open_alarms != null ? (
        <>
          <div className="dv-tile no-glyph"><b>{inc.open_alarms.toLocaleString()}</b><span>alarms open</span></div>
          <div className="dv-tile no-glyph"><b>{(inc.open_alerts ?? 0).toLocaleString()}</b><span>alerts open</span></div>
        </>
      ) : (
        <div className="dv-tile no-glyph">
          <b>{(inc.alarm_total ?? inc.alarms.length).toLocaleString()}</b>
          <span>conditions in all</span>
        </div>
      )}
      <div className="dv-tile no-glyph"><b>{devices}</b><span>devices</span></div>
      <div className="dv-tile no-glyph"><b>{rooms}</b><span>{rooms === 1 ? 'room' : 'rooms'}</span></div>
      {inc.findings.length > 0 && (
        <div className="dv-tile no-glyph"><b>{inc.findings.length}</b><span>findings</span></div>
      )}
    </div>
  );
}

function CopyLink() {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(window.location.href.split('?')[0]);
      setDone(true);
      window.setTimeout(() => setDone(false), 2000);
    } catch { /* clipboard refused: the address bar still has it */ }
  };
  return (
    <button type="button" className="dv-act" onClick={copy} aria-live="polite">
      <ActionGlyph kind="tag" />{done ? 'Link copied' : 'Copy link'}
    </button>
  );
}

// ---------------------------------------------------------------- cause

function CauseCard({ inc, root, peers, folded, onAlarm }: {
  inc: AnomalyIncidentDetail; root: AnomalyIncidentAlarm | null; peers: AnomalyIncidentAlarm[];
  folded: number; onAlarm: (id: string) => void;
}) {
  const ev = inc.evidence;
  const others = (ev.other_root_alarms as string[] | undefined) ?? [];
  const lead = root && peers.length
    ? Math.max(...peers.map((p) => ms(p.first_seen))) - ms(root.first_seen) : null;
  const failed0 = inc.failed ?? [];
  const why: string[] = [];
  if (root) why.push(`${root.device_name} raised the earliest cause alarm at the ${humanise(root.tier ?? inc.tier).toLowerCase()} level`);
  // Which of them had been working: why the cause is the cause.
  const ran = failed0.filter((f) => f.was_running === true).map((f) => f.device_name);
  const stood = failed0.filter((f) => f.was_running === false).map((f) => f.device_name);
  if (ran.length && stood.length) {
    why.push(`${ran.join(', ')} ${ran.length === 1 ? 'was' : 'were'} carrying the load before the alarms; `
      + `${stood.join(', ')} ${stood.length === 1 ? 'was' : 'were'} on standby, not running`);
  }
  // By machine: one that tripped three times is one unit, not three.
  const peerNames = [...new Set(peers.map((p) => p.device_name))].filter((n) => n !== root?.device_name);
  if (peerNames.length) why.push(`${peerNames.length} more ${peerNames.length === 1 ? 'unit' : 'units'} failed within ${duration(0, lead ?? 0)} of it: ${peerNames.join(', ')}`);
  if (folded > 0) why.push(`${folded} ${folded === 1 ? 'condition' : 'conditions'} downstream are explained by it, so the console shows one line, not ${folded + 1}`);
  // The machines to list: the server's, or the cause alone on an old record.
  const failed = inc.failed?.length ? inc.failed : root ? [{
    device_id: root.device_id, device_name: root.device_name, device_type: root.device_type,
    alarm_id: root.id, alarm_type: root.alarm_type, instance: root.instance,
    severity: root.severity, first_seen: root.first_seen, cleared_at: root.cleared_at,
    down: root.state !== 'CLEARED' }] : [];
  if (ev.air_side === 'room') why.push('the heat is on the room’s air side, which this unit serves');

  if (inc.tier === 'room' || !root) {
    return (
      <section className="dv-card ip-cause">
        <h3>Cause<span className="lead">none named</span></h3>
        <p className="ip-lede">{inc.summary ?? 'Heat with no cooling alarm behind it. The room is warm and nothing has said why.'}</p>
      </section>
    );
  }

  return (
    <section className="dv-card ip-cause">
      <h3>What failed<span className="lead">
        {failed.length > 1 ? `${failed.filter((f) => f.down).length} of ${failed.length} still down` : inc.room_name ?? ''}
      </span></h3>
      {/* Every machine that failed, as an equal: its condition, since when,
          and whether it is back. Three chillers down is three lines, not a
          cause and two "peers". The first is the one the incident is named
          for. */}
      <ul className="ip-failed">
        {failed.map((f) => (
          <li key={f.device_id}>
            <button type="button" className={`ip-alarm-line sev-${sevWord(f.severity)}${f.down ? '' : ' is-back'}`}
                    onClick={() => onAlarm(f.alarm_id)} title="Open this alarm">
              <span className="sev">{f.down ? sevWord(f.severity) : 'back'}</span>
              <span className="type">
                <b>{f.device_name}</b> {humanise(f.alarm_type)}{part(f.instance)}
                {(f.trips ?? 1) > 1 && <span className="ip-trips"> · tripped {f.trips} times</span>}
                {/* Whether it had been working before it alarmed: the one
                    that was carrying the load, and the standbys that could
                    not take over. Said only where it is known. */}
                {f.was_running === true && <span className="ip-duty is-on"> · was running</span>}
                {f.was_running === false && <span className="ip-duty"> · on standby, not running</span>}
              </span>
              <span className="when">
                {(f.trips ?? 1) > 1 ? 'first at' : 'since'} {clock(f.first_seen)}
                {f.cleared_at ? ` · ${(f.trips ?? 1) > 1 ? 'last back' : 'cleared'} ${clock(f.cleared_at)}` : ' · still down'}
              </span>
            </button>
          </li>
        ))}
      </ul>
      {/* The device's own words, when they say more than the line above:
          a reading, a limit. "Alarm HighPressure reported by the equipment"
          under "Chiller high pressure" says it twice. */}
      {root.message && /\d/.test(root.message) && <p className="ip-quote">{root.message}</p>}
      {failed.length > 1 && inc.state === 'open' && (
        <p className="ip-hint">Look for what they share first: feeder, controls, chilled water.</p>
      )}
      {/* Whether it has done this before is the next thing to know. */}
      {(inc.record?.earlier_30d ?? 0) > 0 && (
        <p className="ip-again">
          <b>{inc.record!.earlier_30d} earlier {inc.record!.earlier_30d === 1 ? 'incident' : 'incidents'}</b> led
          by {inc.root_device_name ?? root.device_name} in the 30 days before this one. They are listed under Record.
        </p>
      )}

      {/* How the platform chose this cause: for whoever doubts it, after
          whoever has to act on it. */}
      {why.length > 0 && (
        <details className="ip-fold">
          <summary>How the cause was worked out</summary>
          <ul className="ip-why">{why.map((w) => <li key={w}>{w}</li>)}</ul>
        </details>
      )}

      {others.length > 0 && (
        <details className="ip-fold">
          <summary>{others.length} other {others.length === 1 ? 'alarm' : 'alarms'} that could have been the cause</summary>
          <ul className="ip-peers">
            {others.map((aid) => {
              const a = inc.alarms.find((x) => x.id === aid);
              return (
                <li key={aid}>
                  {a ? <Link to={`/devices/${a.device_id}`}>{a.device_name}</Link> : <span className="muted">alarm</span>}
                  <button type="button" className="linklike" onClick={() => onAlarm(aid)}>
                    {a ? humanise(a.alarm_type) : aid.slice(0, 8)}
                  </button>
                  {a && <span className="muted">{clock(a.first_seen)}</span>}
                </li>
              );
            })}
          </ul>
        </details>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- reach

/** The one drawn thing on the page: the root at the left, a branch to each
 *  room it reached, worst first. Each branch is the room's own response in
 *  numbers, and opens that room's alarms. */
function ReachCard({ inc, rooms, cause }: {
  inc: AnomalyIncidentDetail;
  rooms: NonNullable<AnomalyIncidentDetail['evidence']['by_room']>;
  cause: 'cooling' | 'power';
}) {
  const tiers = (inc.evidence.members_by_tier as Record<string, number> | undefined) ?? {};
  const tierRows = Object.entries(tiers).sort((a, b) => b[1] - a[1]);
  const rootName = inc.root_device_name ?? inc.room_name ?? 'cause';
  return (
    <section className="dv-card ip-reach">
      <h3>Reach<span className="lead">{rooms.length === 0 ? 'no room beyond the cause' : `${rooms.length} ${rooms.length === 1 ? 'room' : 'rooms'}`}</span></h3>
      {rooms.length > 0 ? (
        <div className="ip-map">
          <div className="ip-map-root">
            <span className={`ind on ${cause === 'power' ? 'pwr' : 'cool'} sev-${sevWord((inc.evidence.peak ?? inc.evidence.worst))}`} aria-hidden>
              <CategoryGlyph kind={cause} />
            </span>
            <span className="ip-map-root-name">{rootName}</span>
          </div>
          <ul className="ip-branches" aria-label={`Rooms ${rootName} reached`}>
            {rooms.map((r, i) => (
              <li key={r.room_id ?? `none-${i}`} className={i === rooms.length - 1 ? 'is-last' : ''}>
                <span className="ip-branch" aria-hidden />
                <Link className="ip-room" to={r.room_id ? `/?room=${r.room_id}` : '#'}
                      aria-disabled={!r.room_id} title={r.room_id ? 'This room’s alarms' : undefined}>
                  <span className="ip-room-name">{r.room_name ?? 'No room'}</span>
                  <span className="ip-room-n">{r.devices} {r.devices === 1 ? 'device' : 'devices'} · {r.alarms} {r.alarms === 1 ? 'condition' : 'conditions'}</span>
                  <span className={`ip-room-sev ${sevClass(r.worst)}`}>{sevWord(r.worst)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="dv-empty">Every alarm in this incident stands on the cause itself.</p>
      )}
      {tierRows.length > 0 && (
        <p className="ip-tiers">
          <span className="k">By tier</span>
          {tierRows.map(([t, n]) => <span key={t} className="ip-tier">{humanise(t)} <b>{n}</b></span>)}
        </p>
      )}
    </section>
  );
}

// --------------------------------------------------------------- impact

/** How many rooms one chart holds: the rulebook facets past three lines,
 *  and here the table under the chart is the facet - every room is in it. */
const IMPACT_LINES = 3;
/** How long an impact reading stands before a card mounting on it asks
 *  again: the page asks for it ahead of the card, and without this the card
 *  would ask a second time the moment it appeared. */
const IMPACT_STALE_MS = 30_000;

/** Whether the reader is at, or within a screen of, an element - or the
 *  page has been up long enough that what is on screen has been served.
 *  Once true it stays true.
 *
 *  For a section below the fold with a read of its own: what is on screen
 *  is asked for first, and the rest follows without waiting to be scrolled
 *  to, so it is there by the time the reader arrives. */
function useNear(ref: React.RefObject<HTMLElement>, afterMs = 600): boolean {
  const [near, setNear] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (near || !el) return;
    if (typeof IntersectionObserver === 'undefined') { setNear(true); return; }
    const io = new IntersectionObserver(
      (entries) => { if (entries.some((e) => e.isIntersecting)) setNear(true); },
      { rootMargin: '600px 0px' });
    io.observe(el);
    const timer = window.setTimeout(() => setNear(true), afterMs);
    return () => { io.disconnect(); window.clearTimeout(timer); };
  }, [near, ref, afterMs]);
  return near;
}

/** A chart that has not arrived, at the height it will have: the cards under
 *  it stay where they are when the lines land. */
function ChartSkeleton() {
  return <div className="dv-skel ip-chart-skel" role="status" aria-label="Reading" />;
}
const DIRECTION: Record<string, string> = { rising: 'Rising', falling: 'Falling', steady: 'Steady' };
const degC = (v: number | null | undefined) => (v == null ? '-' : `${v.toFixed(1)} °C`);

/** What the incident did to the air, room by room: the hottest intake in
 *  each room it reached, across its window, with what it was before, its
 *  peak, what it is now and which way it is going.
 *
 *  Reach says which rooms and how many alarms. This says how bad: four
 *  hundred "inlet high" alarms at 27.5 C is a different afternoon from six
 *  at 38 C, and only the temperature tells them apart. */
function ImpactCard({ inc, root }: { inc: AnomalyIncidentDetail; root: AnomalyIncidentAlarm | null }) {
  const open = inc.state === 'open';
  const { data, isLoading, error } = useQuery({
    queryKey: ['incident-impact', inc.id],
    queryFn: () => api.incidentImpact(inc.id),
    // Only an open incident is still moving.
    refetchInterval: open ? 60_000 : false,
    staleTime: IMPACT_STALE_MS, retry: false,
  });
  const rooms = data?.rooms ?? [];
  // What the record already says it reached: how many charts and rows to
  // hold room for until the temperatures arrive.
  const expected = Math.max(1, (inc.evidence.by_room ?? []).length);
  const drawn = rooms.slice(0, IMPACT_LINES);
  // Named by the room alone: the caption already says what is measured, and
  // "Hottest intake · Server Hall B" at a line's end took a quarter of the
  // chart's width to say it again.
  const series: Series[] = drawn.map((r) => ({
    metric: r.room_name ?? 'No room', instance: '', unit: '°C',
    points: r.points.map(([t, v]) => [ms(t), v]),
  }));
  const win: [number, number] | undefined = data ? [ms(data.since), ms(data.until)] : undefined;
  // The recommended ceiling, as the reference the lines are read against.
  const reference: Series[] = data && win ? [{
    metric: `Recommended max ${data.limit_c}`, instance: '', unit: '°C',
    points: [[win[0], data.limit_c], [win[1], data.limit_c]],
  }] : [];
  const marks: ChartMark[] = root ? [{
    start: ms(root.first_seen), end: root.cleared_at ? ms(root.cleared_at) : null,
    severity: root.severity, label: `${root.device_name} ${humanise(root.alarm_type)}`,
  }] : [];
  // Rooms with racks that gave no intake reading, as the server names
  // them: rows of their own, so a hall is never silently absent. A plant
  // room has no racks and is not one of them.
  const unmeasured = (data?.unmeasured ?? []).map((r) => r.room_name ?? 'a room');
  // One scale for every room's chart, the limit included.
  const drawnValues = drawn.flatMap((r) => r.points.map((p) => p[1])).filter((v) => Number.isFinite(v));
  const shared: [number, number] | undefined = data && drawnValues.length
    ? [Math.min(...drawnValues, data.limit_c), Math.max(...drawnValues, data.limit_c)] : undefined;
  const hottest = rooms[0];
  const lead = !data ? '' : rooms.length === 0 ? 'no intake readings'
    : `hottest ${degC(hottest.peak_c ?? hottest.before_c)} in ${hottest.room_name ?? 'a room'}`;
  return (
    <section className="dv-card ip-impact">
      <h3>Impact on the air<span className="lead">{lead}</span></h3>
      {isLoading && (
        <div aria-busy>
          <p className="ip-chart-cap"><span className="dv-skel">Hottest intake air, room by room</span></p>
          <div className="ip-rooms-grid">
            {Array.from({ length: Math.min(IMPACT_LINES, expected) }, (_, i) => (
              <div key={i} className="ip-chart">
                <p className="ip-facet-cap"><span className="dv-skel">A room and its peak</span></p>
                <ChartSkeleton />
              </div>
            ))}
          </div>
          <div className="dv-skel ip-table-skel" style={{ height: (expected + 1) * 34 }} />
        </div>
      )}
      {error && <Notice tone="error">{String((error as Error).message)}</Notice>}
      {data && rooms.length === 0 && (
        <p className="dv-empty">
          No intake temperature was recorded in the rooms this incident reached,
          so there is nothing to say about how hot they ran.
        </p>
      )}
      {data && rooms.length > 0 && (
        <>
          {/* A chart for each room, on one scale. On one frame two halls that
              ran alike were one line: the second drawn exactly over the first. */}
          <p className="ip-chart-cap">
            Hottest intake air, room by room
            {rooms.length > IMPACT_LINES ? `: the ${IMPACT_LINES} hottest of ${data.rooms_total}` : ''}
          </p>
          <div className="ip-rooms-grid">
            {drawn.map((r, i) => (
              <div key={r.room_id ?? i} className="ip-chart">
                <p className="ip-facet-cap">
                  <b>{r.room_name ?? 'No room'}</b> peak {degC(r.peak_c)}
                  {r.peak_at ? ` at ${clock(r.peak_at).slice(0, 5)}` : ''}
                </p>
                <Maxable title={`Hottest intake air in ${r.room_name ?? 'a room'}`}>
                  <TimeChart series={[series[i]]} unit="°C" bucketMs={data.bucket_s * 1000}
                             reference={reference} marks={marks} window={win} range={shared} fit />
                </Maxable>
              </div>
            ))}
          </div>
          <div className="table-frame">
            <table className="ip-table ip-impact-table">
              <thead>
                <tr>
                  <th>Room</th>
                  <th className="num">Before</th>
                  <th className="num">Peak</th>
                  <th className="num">{open ? 'Now' : 'At the end'}</th>
                  {open && <th>Direction</th>}
                  <th>Above {data.limit_c} °C</th>
                </tr>
              </thead>
              <tbody>
                {rooms.map((r) => (
                  <tr key={r.room_id}>
                    <td>
                      <Link to={`/?room=${r.room_id}`} title="This room’s alarms">{r.room_name ?? 'No room'}</Link>
                      <span className="ip-impact-n"> {r.sensors} {r.sensors === 1 ? 'sensor' : 'sensors'}</span>
                    </td>
                    {r.before_c != null && r.before_c > data.limit_c ? (
                      <td className="num is-rising" title="Already above the limit in the half hour before this incident">
                        {degC(r.before_c)}<span className="ip-impact-n"> above limit</span>
                      </td>
                    ) : <td className="num">{degC(r.before_c)}</td>}
                    <td className={`num${r.peak_c != null && r.peak_c > data.allowable_c ? ' is-over' : ''}`}>
                      {degC(r.peak_c)}{r.peak_at ? <span className="ip-impact-n"> {clock(r.peak_at).slice(0, 5)}</span> : null}
                    </td>
                    <td className="num">{degC(r.now_c)}</td>
                    {open && (
                      <td className={r.direction === 'rising' ? 'is-rising' : ''}>
                        {r.direction ? DIRECTION[r.direction] : '-'}
                      </td>
                    )}
                    <td>
                      {!r.above_since ? 'Stayed within'
                        : r.back_at
                          ? `${duration(ms(r.above_since), ms(r.back_at))}, back ${clock(r.back_at).slice(0, 5)}`
                          : open ? `${duration(ms(r.above_since), ms(r.now_at ?? data.until))} so far`
                            // Over, and this room had not come back when its window ended.
                            : `${duration(ms(r.above_since), ms(r.now_at ?? data.until))}, still above at the end`}
                    </td>
                  </tr>
                ))}
                {unmeasured.map((name) => (
                  <tr key={name} className="is-none">
                    <td>{name}</td>
                    <td colSpan={open ? 5 : 4}>no intake-air reading in this window</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="ip-chart-note">
            Each room's hottest rack probe or server inlet. Before is the half hour ahead of the incident.
            {data.rooms_total > rooms.length ? ` ${data.rooms_total - rooms.length} cooler rooms are not listed.` : ''}
          </p>
        </>
      )}
    </section>
  );
}

// ------------------------------------------------------------- evidence

/** Two pictures: the root's own reading across the incident, with its
 *  alarms as bars under the axis, and the intake air of one hot device per
 *  room it reached. The window runs from an hour before the root to a
 *  quarter hour after the resolution, or to now. */
function EvidenceCard({ inc, root }: { inc: AnomalyIncidentDetail; root: AnomalyIncidentAlarm | null }) {
  const [openTrace, setOpenTrace] = useState(false);
  const open = inc.state === 'open';
  const start = ms(inc.opened_at) - 3600_000;
  const end = inc.resolved_at ? ms(inc.resolved_at) + 900_000 : Date.now();
  const startIso = new Date(start).toISOString();
  const endIso = new Date(end).toISOString();
  const span = `${startIso.slice(0, 16)}|${endIso.slice(0, 16)}`;
  const isChiller = (t?: string | null) => /chiller/i.test(t ?? '');
  const isUnit = (t?: string | null) => /crah|crac|ahu/i.test(t ?? '');

  type Many = { device_id: string; device_name: string; out: HistoryOut | null }[];
  const lines = (data: Many | undefined, keep: (x: Series) => boolean = () => true): Series[] =>
    (data ?? []).flatMap((d) => (d.out?.series ?? []).filter((x) => x.points.length > 0 && keep(x))
      .map((x) => ({ ...x, instance: d.device_name })));
  const grain = (data: Many | undefined) => BUCKET_MS[(data ?? []).find((d) => d.out)?.out?.interval ?? '1m'] ?? 60_000;

  // 1. The machines that failed, doing what they failed at. A chiller that
  //    trips stops compressing: its load falls to nothing, and comes back.
  const failedChillers = useMemo(() => {
    if (!root || !isChiller(root.device_type)) return [];
    const all = inc.failed?.length ? inc.failed
      : [{ device_id: root.device_id, device_name: root.device_name, device_type: root.device_type }];
    return all.filter((f) => isChiller(f.device_type)).slice(0, 4)
      .map((f) => ({ device_id: f.device_id, device_name: f.device_name }));
  }, [inc, root]);
  const rootMetricsList = rootMetrics(root?.device_type);
  // 3. The link between the plant and the halls: the air the cooling units
  //    were blowing. One unit from each room first, four lines at most.
  const units = useMemo(() => {
    const seen = new Set<string>();
    const all: { device_id: string; device_name: string; room: string }[] = [];
    for (const a of [...inc.alarms].sort((x, y) => x.first_seen.localeCompare(y.first_seen))) {
      if (!isUnit(a.device_type) || a.device_id === root?.device_id || seen.has(a.device_id)) continue;
      seen.add(a.device_id);
      all.push({ device_id: a.device_id, device_name: a.device_name,
                 room: (a as { room_name?: string | null }).room_name ?? '' });
    }
    const rooms = new Set<string>();
    const first = all.filter((u) => (rooms.has(u.room) ? false : (rooms.add(u.room), true)));
    return [...first, ...all.filter((u) => !first.includes(u))].slice(0, 4);
  }, [inc, root]);

  // Every line on this card in ONE read. It was a request per device per
  // chart - eleven for a three-chiller incident - and a browser sends six at
  // a time to one host, so the last charts waited over a second for a turn.
  // And not before the reader is near it: the card is below the fold, and
  // what is on screen is asked for first.
  const cardRef = useRef<HTMLElement>(null);
  const near = useNear(cardRef);
  const asked = useMemo(() => {
    const ids = [...new Set([
      ...failedChillers.map((f) => f.device_id), ...(root ? [root.device_id] : []),
      ...units.map((u) => u.device_id)])];
    const metrics = [...new Set([
      ...(failedChillers.length ? ['compressor_load_pct', 'water_supply_temp'] : []),
      ...(root ? rootMetricsList : []), ...(units.length ? ['supply_air_temp'] : [])])];
    return { ids, metrics };
  }, [failedChillers, root, units, rootMetricsList.join(',')]);
  const hist = useQuery({
    queryKey: ['incident-evidence-history', inc.id, asked.ids.join(','), asked.metrics.join(','), span],
    queryFn: () => api.historyBatch(asked.ids, asked.metrics, startIso, endIso),
    enabled: near && asked.ids.length > 0, retry: false,
    // An open incident's window ends at "now", so its key moves each minute:
    // keep the lines drawn while the next minute's are read.
    placeholderData: (prev) => prev,
  });
  // Not yet asked for is not yet arrived, to the reader.
  const reading = !hist.data && !hist.isError;
  const byDevice = useMemo(
    () => new Map((hist.data?.items ?? []).map((h) => [h.device_id, h])), [hist.data]);
  /** One reading from several devices, a line each, named by the device. */
  const pick = (devices: { device_id: string; device_name: string }[], metrics: string[]): Many | undefined =>
    !hist.data ? undefined : devices.map((d) => {
      const h = byDevice.get(d.device_id);
      return { ...d, out: h ? { ...h, series: h.series.filter((x) => metrics.includes(x.metric)) } : null };
    });
  const loadHist = { data: pick(failedChillers, ['compressor_load_pct']), isLoading: reading };
  const loadSeries = lines(loadHist.data);
  // The water each of them was sending out. The cause the incident names is
  // the first to alarm, and that can be a standby machine that was not
  // running: its sensors sit in still water and read the same before, during
  // and after (CHL3-DC2-CP at 9.5 C against a 7 C setpoint, 2026-11-30).
  // Every failed chiller on one frame shows which one was carrying the load
  // and what its water did.
  const supplyHist = { data: pick(failedChillers, ['water_supply_temp']), isLoading: reading };
  // Named by the machine alone: beside a setpoint the chart is "mixed", and
  // each line would read "Water Supply Temperature - CHL1-DC2-CP".
  const supplySeries = lines(supplyHist.data, (x) => !/cond/i.test(x.instance ?? ''))
    .map((x) => ({ ...x, metric: x.instance ?? x.metric, instance: '' }));

  // 2. The cause's own readings. For a chiller, the chilled water it sends
  //    out and takes back - not the condenser side, which says nothing here.
  const rootHist = {
    data: root ? pick([{ device_id: root.device_id, device_name: root.device_name }], rootMetricsList)?.[0]?.out ?? undefined : undefined,
    isLoading: reading,
  };
  const rootAll = (rootHist.data?.series ?? []).filter((s) => s.points.length > 0
    && !(isChiller(root?.device_type) && /cond/i.test(s.instance ?? '')));
  // The setpoint is what the water is measured against, not a third thing
  // measured: a reference. It also keeps the frame honest - without it a
  // tenth of a degree of sensor noise filled the whole height.
  const rootSeries = rootAll.filter((s) => !/setpoint/i.test(s.metric));
  const rootReference = rootAll.filter((s) => /setpoint/i.test(s.metric))
    .map((s) => ({ ...s, metric: 'Setpoint', instance: '' }));
  // Chillers that never compressed in the window: on the chart, and said.
  const idle = (loadHist.data ?? []).filter((d) => {
    const pts = (d.out?.series ?? []).flatMap((x) => x.points);
    return pts.length > 0 && pts.every((pt) => pt[1] <= 0);
  }).map((d) => d.device_name);
  const rootCaption = !root ? '' : isChiller(root.device_type)
    ? `${root.device_name}: chilled water, supply and return`
    : `${root.device_name}: ${rootSeries.length
      ? [...new Set(rootSeries.map((s) => humanise(s.metric)))].join(', ')
      : humanise(rootMetricsList[0])}`;

  const airHist = { data: pick(units, ['supply_air_temp']), isLoading: reading };
  const airSeries = lines(airHist.data);

  const rootMarks: ChartMark[] = root ? inc.alarms
    .filter((a) => a.device_id === root.device_id)
    .map((a) => ({ start: ms(a.first_seen), end: a.cleared_at ? ms(a.cleared_at) : null,
                   severity: a.severity, label: humanise(a.alarm_type) })) : [];
  const causeMark: ChartMark[] = root ? [{
    start: ms(root.first_seen), end: root.cleared_at ? ms(root.cleared_at) : null,
    severity: root.severity, label: `${root.device_name} ${humanise(root.alarm_type)}`,
  }] : [];
  const coolingRoot = root && /chiller|crah|crac|cdu|ahu|pump|cooling/i.test(root.device_type);
  const win: [number, number] = [start, end];

  return (
    <section className="dv-card ip-evidence" ref={cardRef}>
      <h3>Evidence<span className="lead">{dayOf(startIso)} {clock(startIso).slice(0, 5)} to {inc.resolved_at ? clock(endIso).slice(0, 5) : 'now'}</span></h3>
      {hist.isError && <Notice tone="error">{String((hist.error as Error).message)}</Notice>}
      {failedChillers.length > 0 && (
        <div className="ip-chart">
          <p className="ip-chart-cap">
            {failedChillers.length === 1 ? 'The failed chiller' : `The ${failedChillers.length} failed chillers`}: compressor load
          </p>
          {loadHist.isLoading && <ChartSkeleton />}
          {!loadHist.isLoading && loadSeries.length === 0 && <p className="dv-empty">No compressor load was recorded for this window.</p>}
          {loadSeries.length > 0 && (
            <Maxable title="The failed chillers: compressor load">
              <TimeChart series={loadSeries} unit={loadSeries[0].unit} bucketMs={grain(loadHist.data)}
                         marks={causeMark} window={win} fit />
            </Maxable>
          )}
        </div>
      )}
      {failedChillers.length > 0 && (
        <div className="ip-chart">
          <p className="ip-chart-cap">Chilled water leaving {failedChillers.length === 1 ? 'the failed chiller' : 'each failed chiller'}</p>
          {supplyHist.isLoading && <ChartSkeleton />}
          {!supplyHist.isLoading && supplySeries.length === 0 && <p className="dv-empty">No chilled-water temperature was recorded for this window.</p>}
          {supplySeries.length > 0 && (
            <>
              <Maxable title="Chilled water leaving each failed chiller">
                <TimeChart series={supplySeries} unit={supplySeries[0].unit} bucketMs={grain(supplyHist.data)}
                           reference={rootReference} marks={causeMark} window={win} fit />
              </Maxable>
              {idle.length > 0 && (
                <p className="ip-chart-note">
                  {idle.join(' and ')} {idle.length === 1 ? 'was' : 'were'} not running in this window:
                  no compressor load, so {idle.length === 1 ? 'its' : 'their'} reading is still water, not supply.
                </p>
              )}
            </>
          )}
        </div>
      )}
      {root && failedChillers.length === 0 && (
        <div className="ip-chart">
          <p className="ip-chart-cap">{rootCaption}</p>
          {rootHist.isLoading && <ChartSkeleton />}
          {!rootHist.isLoading && rootSeries.length === 0 && (
            <p className="dv-empty">No {humanise(rootMetricsList[0]).toLowerCase()} history for this window.</p>
          )}
          {rootSeries.length > 0 && rootHist.data && (
            <Maxable title={rootCaption}>
              <TimeChart series={rootSeries} unit={rootSeries[0].unit}
                         bucketMs={BUCKET_MS[rootHist.data.interval] ?? 60_000}
                         reference={rootReference} marks={rootMarks} window={win} fit />
            </Maxable>
          )}
        </div>
      )}
      {units.length > 0 && (
        <div className="ip-chart">
          <p className="ip-chart-cap">Supply air from cooling units in the rooms it reached</p>
          {airHist.isLoading && <ChartSkeleton />}
          {!airHist.isLoading && airSeries.length === 0 && <p className="dv-empty">No supply-air history for this window.</p>}
          {airSeries.length > 0 && (
            <Maxable title="Supply air from cooling units in the rooms it reached">
              <TimeChart series={airSeries} unit={airSeries[0].unit} bucketMs={grain(airHist.data)}
                         marks={causeMark} window={win} fit />
            </Maxable>
          )}
        </div>
      )}
      {!root && units.length === 0 && <p className="dv-empty">Nothing to draw: this incident names no cause device.</p>}
      {/* The plant as it is this minute: worth having while it is happening,
          and the wrong moment once it is over - the charts above are that. */}
      {coolingRoot && open && (
        <details className="ip-fold" open={openTrace} onToggle={(e) => setOpenTrace((e.target as HTMLDetailsElement).open)}>
          <summary>The chilled-water plant now</summary>
          {openTrace && <CoolingTrace deviceId={root!.device_id} plantOnly />}
        </details>
      )}
    </section>
  );
}

// ------------------------------------------------------------- timeline

type EvKind = 'root' | 'peer' | 'member' | 'folded' | 'finding' | 'clear' | 'resolved'
  /** The platform declaring the incident; a failed machine coming back; a
   *  condition the incident let go of. Never grouped: each is a moment. */
  | 'declared' | 'restored' | 'released'
  /** Something a person did; a turn of the incident itself. */
  | 'action' | 'phase';
type Ev = { t: number; kind: EvKind; title: string; sub?: string; severity?: string;
            alarmId?: string; deviceId?: string;
            /** Who did it, on an action. */
            by?: string;
            /** Said in place of the role's own word. */
            roleText?: string;
            /** What alike events share, when it is not the sub itself: a
             *  detector id, so thirty findings with thirty summaries fold. */
            group?: string; label?: string };
/** A row of the spine: one event, or a wave of alike events. Seven hundred
 *  PDUs saying "ambient high" inside two minutes is one thing happening,
 *  and the reader wants it as one row that opens, not seven hundred. */
type Row = { key: string; t: number; kind: EvKind; severity?: string; one?: Ev; wave?: Ev[]; sub?: string };

const WAVE_GAP_MS = 180_000;
/** A wave in devices, which is what it says - and in conditions too when a
 *  device raised more than one (a PDU's two probes): "36 devices" used to
 *  count the conditions. */
function waveCount(wave: Ev[]): string {
  const devices = new Set(wave.map((e) => e.deviceId ?? e.title)).size;
  const d = `${devices} ${devices === 1 ? 'device' : 'devices'}`;
  return wave.length > devices ? `${d}, ${wave.length} conditions` : d;
}
const GROUPABLE = new Set<EvKind>(['member', 'folded', 'clear', 'finding']);

function buildRows(events: Ev[]): Row[] {
  const out: Row[] = [];
  const open = new Map<string, Row>();
  for (const e of events) {
    if (!GROUPABLE.has(e.kind)) {
      out.push({ key: `${e.kind}-${e.alarmId ?? e.title}-${e.t}`, t: e.t, kind: e.kind, severity: e.severity, one: e });
      continue;
    }
    const k = `${e.kind}|${e.group ?? e.sub ?? ''}|${e.severity ?? ''}`;
    const g = open.get(k);
    const last = g?.wave?.[g.wave.length - 1];
    if (g && last && e.t - last.t <= WAVE_GAP_MS) { g.wave!.push(e); continue; }
    const row: Row = { key: `${k}-${e.t}`, t: e.t, kind: e.kind, severity: e.severity, sub: e.label ?? e.sub, wave: [e] };
    open.set(k, row);
    out.push(row);
  }
  // A wave of one is just the event.
  for (const r of out) if (r.wave && r.wave.length === 1) { r.one = r.wave[0]; delete r.wave; }
  return out.sort((x, y) => x.t - y.t || (x.kind === 'root' ? -1 : y.kind === 'root' ? 1 : 0));
}

/** The spine. What happened, in order: the cause, what failed with it, the
 *  waves of consequences, what people did, and the moments the incident
 *  itself turned - started, peaked, cause restored, resolved. Alike
 *  consequences inside a few minutes collapse to one row that opens.
 *
 *  Above it, the incident's shape: how many conditions were open at each
 *  moment. A reader sees at a glance whether it is still climbing. */
/** The incident's shape: how many conditions were open at each moment (+1
 *  when one was raised, -1 when it cleared or the incident let go of it),
 *  with the most there were at once and when. Computed in one place - the
 *  chart, the Peak marker and the Record tab all read this, where they used
 *  to show three figures from three sources. */
function incidentShape(inc: AnomalyIncidentDetail, tEnd: number) {
  const t0 = ms(inc.opened_at);
  const steps: [number, number][] = [];
  for (const a of inc.alarms) {
    if (a.alarm_type === 'cascade_incident') continue;
    steps.push([ms(a.first_seen), 1]);
    const end = a.role === 'released' ? a.released_at : a.cleared_at;
    if (end) steps.push([ms(end), -1]);
  }
  steps.sort((x, y) => x[0] - y[0]);
  const N = 48;
  const from = Math.min(t0, steps[0]?.[0] ?? t0);
  const span = Math.max(1, tEnd - from);
  const points: [number, number][] = [];
  let i = 0; let open = 0; let peak = 0; let peakAt = from;
  for (let k = 0; k <= N; k++) {
    const t = from + (span * k) / N;
    while (i < steps.length && steps[i][0] <= t) {
      open += steps[i][1];
      if (open > peak) { peak = open; peakAt = steps[i][0]; }
      i++;
    }
    points.push([t, Math.max(0, open)]);
  }
  return { points, peak, peakAt, from, bucket: span / N, now: Math.max(0, open) };
}

/** A chart with the maximize glyph every chart here carries: inline by
 *  default, big on demand, the same children in both places. */
function Maxable({ title, children }: { title: string; children: React.ReactNode }) {
  const [max, setMax] = useState(false);
  return (
    <div className="ip-maxable">
      <button type="button" className="asset-max ip-max" aria-label={`Maximize ${title}`}
              title="Maximize" onClick={() => setMax(true)}><MaxGlyph /></button>
      {children}
      {max && <MaxModal title={title} onClose={() => setMax(false)}>{children}</MaxModal>}
    </div>
  );
}

/** The incident's shape, across the page above everything else: how many
 *  conditions were open at each moment, with the phases under the axis.
 *
 *  It sat in the timeline rail, which is 400 px wide, and the chart is drawn
 *  on a 720-unit canvas and scaled to its container: at 55 % its axis and
 *  its tooltip were five-pixel type. Here it is at its own size, and it is
 *  what it always was - the summary of the whole incident, not one of the
 *  rows of its history. */
function ShapeCard({ inc }: { inc: AnomalyIncidentDetail }) {
  const open = inc.state === 'open';
  const tEnd = inc.resolved_at ? ms(inc.resolved_at) : Date.now();
  const shape = useMemo(() => incidentShape(inc, tEnd), [inc, tEnd]);
  if (shape.peak <= 1) return null;
  // The phases, as the bars under the axis every time chart draws its
  // episodes with: the cause down, then the recovery after it.
  const causes = inc.alarms.filter((a) => (a.role === 'root' || a.role === 'peer'));
  const restored = causes.length > 0 && causes.every((a) => a.cleared_at)
    ? Math.max(...causes.map((a) => ms(a.cleared_at))) : null;
  const marks: ChartMark[] = [{
    start: ms(inc.opened_at), end: restored, severity: 'CRITICAL', label: 'Cause down',
  }];
  if (restored != null) {
    marks.push({ start: restored, end: inc.resolved_at ? ms(inc.resolved_at) : null,
                 severity: 'WARNING', label: 'Recovering' });
  }
  return (
    <section className="dv-card ip-shape-card">
      <h3>Shape of the incident
        <span className="lead">
          peak {shape.peak.toLocaleString()} conditions open at {clock(new Date(shape.peakAt).toISOString()).slice(0, 5)}
          {open ? `, ${shape.now.toLocaleString()} now` : ''}
        </span>
      </h3>
      <Maxable title="Shape of the incident: conditions open over time">
        <TimeChart series={[{ metric: 'Conditions open', instance: '', unit: '', points: shape.points }]}
                   unit="" bucketMs={shape.bucket} window={[shape.from, tEnd]} marks={marks} fit />
      </Maxable>
      <p className="ip-chart-note">
        Conditions open at each moment. Under the axis: the cause down
        {restored != null ? ', then the recovery after it was restored' : ' (not yet restored)'}.
      </p>
    </section>
  );
}

type TlView = 'all' | 'causes' | 'actions' | 'noclears';
const TL_VIEWS: { key: TlView; label: string }[] = [
  { key: 'all', label: 'All' }, { key: 'causes', label: 'Causes' },
  { key: 'actions', label: 'Actions' }, { key: 'noclears', label: 'No clears' },
];
const CAUSE_KINDS = new Set<EvKind>(['root', 'peer', 'restored', 'phase', 'declared']);
const ACTION_KINDS = new Set<EvKind>(['action', 'phase', 'declared', 'released']);

/** What a person did to the alarms that stand for the incident. The record
 *  also holds every raise; those are on the spine already as alarms. */
function actionOf(e: NonNullable<AnomalyIncidentDetail['record']>['log'][number]): string | null {
  // The platform's own hands are not a person's: a detector or the
  // reconciler clearing an alarm was listed as "Cleared by hand by analytics".
  const person = Boolean(e.actor)
    && !['system', 'device', 'correlation', 'analytics', 'reconciliation', 'platform'].includes(e.actor!);
  switch (e.action) {
    case 'acknowledged': return 'Acknowledged';
    case 'shelved': return 'Shelved';
    case 'unshelved': return 'Returned from the shelf';
    case 'cleared': return person ? 'Cleared by hand' : null;
    case 'escalated': return `Escalated to ${(e.severity ?? '').toLowerCase()}`;
    case 'deescalated': return `Lowered to ${(e.severity ?? '').toLowerCase()}`;
    default: return null;
  }
}

/** Whether the page is at the width where it becomes one column: the same
 *  breakpoint the stylesheet stacks the rail at. */
function useNarrow(): boolean {
  const query = '(max-width: 1400px)';
  const [narrow, setNarrow] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const m = window.matchMedia(query);
    const on = () => setNarrow(m.matches);
    m.addEventListener('change', on);
    return () => m.removeEventListener('change', on);
  }, []);
  return narrow;
}

/** The page's right rail: the timeline, and beside it the assistant when
 *  one is switched on and the reader may use it (operators and above).
 *
 *  A tab in the rail, not a panel over the page: an operator asking a
 *  question keeps the charts and the cause in view while the answer comes.
 *  With the assistant off the rail is the timeline alone, exactly as it was. */
function Rail(props: {
  inc: AnomalyIncidentDetail; root: AnomalyIncidentAlarm | null; onAlarm: (id: string) => void;
}) {
  const status = useQuery({ queryKey: ['llm-status'], queryFn: api.llmStatus,
                            staleTime: 60_000, retry: false });
  // The assistant is a drawer on the page's right edge, opened from the
  // header. Beside the timeline it took the timeline's place, and the two
  // are what an operator reads together. Docked, it narrows the page and
  // covers nothing; below the width where the page is one column there is
  // no room to narrow, so it is a sheet over the page instead.
  const narrow = useNarrow();
  const [open, setOpen] = useState(
    () => !window.matchMedia('(max-width: 1400px)').matches
      && sessionStorage.getItem(DRAWER_KEY) === '1');
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  // Before the paint, not after it: with the status already in hand the
  // button belongs to the header's first frame.
  useLayoutEffect(() => { setSlot(document.getElementById('ip-assistant-slot')); }, [narrow]);
  const data = status.data;
  const enabled = !!data && data.enabled === true && atLeast('operator');
  const docked = enabled && open && !narrow;
  useEffect(() => { sessionStorage.setItem(DRAWER_KEY, open ? '1' : '0'); }, [open]);
  // How wide the reader left it. Its left edge drags; the page beside it
  // takes what is left.
  const [width, setWidth] = useState(() => clampWidth(Number(localStorage.getItem(WIDTH_KEY)) || DRAWER_W));
  const [dragging, setDragging] = useState(false);
  useEffect(() => {
    document.body.classList.toggle('has-assistant-drawer', docked);
    if (docked) document.body.style.setProperty('--as-w', `${width}px`);
    return () => {
      document.body.classList.remove('has-assistant-drawer');
      document.body.style.removeProperty('--as-w');
    };
  }, [docked, width]);
  useEffect(() => { localStorage.setItem(WIDTH_KEY, String(width)); }, [width]);
  const grip = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(true);
    document.body.classList.add('as-resizing');
    // The pointer is in screen pixels and the width is the page's own.
    const move = (ev: PointerEvent) => setWidth(clampWidth(toCss(window.innerWidth - ev.clientX)));
    const up = () => {
      setDragging(false);
      document.body.classList.remove('as-resizing');
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
  };
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      // Not while something is open on top of it: that Escape is its.
      if (e.key === 'Escape' && !document.querySelector('.modal-scrim, .max-modal')) setOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open]);
  const panel = <AssistantPanel inc={props.inc} onAlarm={props.onAlarm} onClose={() => setOpen(false)} />;
  return (
    <>
      <Timeline {...props} />
      {enabled && slot && createPortal(
        <button type="button" className="dv-act as-open" aria-expanded={open}
                aria-controls="as-drawer" onClick={() => setOpen((v) => !v)}>
          <ActionGlyph kind="ask" />Ask assistant
        </button>, slot)}
      {enabled && open && createPortal(narrow ? (
        <div className="as-sheet-scrim" onMouseDown={(e) => { if (e.target === e.currentTarget) setOpen(false); }}>
          <div className="as-sheet" id="as-drawer" role="dialog" aria-label="Assistant">{panel}</div>
        </div>
      ) : (
        <div className="as-drawer" id="as-drawer">
          <div className={`as-grip${dragging ? ' is-dragging' : ''}`} role="separator" tabIndex={0}
               aria-orientation="vertical" aria-label="Resize the assistant"
               aria-valuemin={DRAWER_MIN} aria-valuemax={DRAWER_MAX} aria-valuenow={width}
               title="Drag to resize. Double-click to reset."
               onPointerDown={grip} onDoubleClick={() => setWidth(DRAWER_W)}
               onKeyDown={(e) => {
                 if (e.key === 'ArrowLeft') { e.preventDefault(); setWidth((w) => clampWidth(w + 24)); }
                 if (e.key === 'ArrowRight') { e.preventDefault(); setWidth((w) => clampWidth(w - 24)); }
               }} />
          {panel}
        </div>
      ), document.body)}
    </>
  );
}

/** Whether the drawer was left open, for this tab's session. */
const DRAWER_KEY = 'dcim.assistant.open';
/** How wide it was left, kept across sessions. */
const WIDTH_KEY = 'dcim.assistant.width';
const DRAWER_W = 420;
const DRAWER_MIN = 360;
const DRAWER_MAX = 720;
const clampWidth = (w: number) => Math.round(Math.min(DRAWER_MAX, Math.max(DRAWER_MIN, w)));

function Timeline({ inc, root, onAlarm }: {
  inc: AnomalyIncidentDetail; root: AnomalyIncidentAlarm | null; onAlarm: (id: string) => void;
}) {
  const [showAll, setShowAll] = useState(false);
  const [opened, setOpened] = useState<Set<string>>(() => new Set());
  // Newest first while it is open - what is happening now is the question -
  // and from the start once it is over, when it is read as a story.
  const [order, setOrder] = useState<'oldest' | 'newest'>(inc.state === 'open' ? 'newest' : 'oldest');
  const [view, setView] = useState<TlView>('all');
  const t0 = ms(inc.opened_at);
  const tEnd = inc.resolved_at ? ms(inc.resolved_at) : Date.now();

  const shape = useMemo(() => incidentShape(inc, tEnd), [inc, tEnd]);

  const rows = useMemo(() => {
    const ev: Ev[] = [];
    // The platform saying "this is an incident": its own summary alarm, sent
    // apart from the conditions because it is not one of them.
    if (inc.declared) {
      ev.push({ t: ms(inc.declared.at), kind: 'declared', title: 'Incident declared',
                sub: 'three or more devices affected',
                alarmId: inc.declared.alarm_id });
    }
    for (const a of inc.alarms) {
      if (a.alarm_type === 'cascade_incident') continue;
      const cause = a.role === 'root' || a.role === 'peer';
      // What it let go of was a consequence while it was here.
      ev.push({ t: ms(a.first_seen), kind: a.role === 'released' ? 'member' : a.role,
                title: a.device_name, sub: humanise(a.alarm_type),
                // A second trip of the same machine is that, not another cause.
                roleText: a.again ? 'tripped again' : undefined,
                severity: a.severity, alarmId: a.id, deviceId: a.device_id });
      if (a.role === 'released' && a.released_at) {
        ev.push({ t: ms(a.released_at), kind: 'released', title: a.device_name,
                  sub: `${humanise(a.alarm_type)} is still open, and is no longer part of this incident`
                    + (a.released_to ? `. It is now under “${a.released_to}”` : ''),
                  alarmId: a.id, deviceId: a.device_id });
        continue;
      }
      if (a.cleared_at) {
        // A failed machine coming back is the turning point of the
        // incident, not one more clear among seven hundred.
        ev.push({ t: ms(a.cleared_at), kind: cause ? 'restored' : 'clear', title: a.device_name,
                  sub: cause ? `${humanise(a.alarm_type)} cleared: back in service` : humanise(a.alarm_type),
                  alarmId: a.id, deviceId: a.device_id });
      }
    }
    // The incident's own turns, as markers down the spine.
    ev.push({ t: Math.min(t0, shape.from) - 1, kind: 'phase', title: 'Started' });
    // A peak is one once it is behind: while the count is still at its
    // highest the incident may be climbing, and "Peak" said it had turned.
    if (shape.peak > 1 && (inc.state !== 'open' || shape.now < shape.peak)) {
      ev.push({ t: shape.peakAt + 1, kind: 'phase', title: 'Peak',
                sub: `${shape.peak.toLocaleString()} conditions open at once` });
    }
    const failed = inc.failed ?? [];
    // Restored when the LAST cause alarm cleared: a machine's alarm that
    // cleared, came back and cleared again is not restored at the first.
    const causes = inc.alarms.filter((a) => (a.role === 'root' || a.role === 'peer')
      && a.alarm_type !== 'cascade_incident');
    const restored = failed.length > 0 && causes.length > 0 && causes.every((a) => a.cleared_at);
    if (restored) {
      const at = Math.max(...causes.map((a) => ms(a.cleared_at)));
      ev.push({ t: at + 1, kind: 'phase', title: 'Cause restored',
                sub: `${failed.length === 1 ? 'the failed machine is' : `all ${failed.length} failed machines are`} back` });
    } else if (inc.evidence.recovering_since) {
      ev.push({ t: ms(inc.evidence.recovering_since), kind: 'phase', title: 'Recovering',
                sub: 'every cause alarm has cleared; consequences remain' });
    }
    // What people did.
    for (const e of inc.record?.log ?? []) {
      const what = actionOf(e);
      if (!what) continue;
      const d = (e.detail ?? {}) as Record<string, unknown>;
      ev.push({ t: ms(e.ts), kind: 'action', title: what,
                sub: `${e.device_name ?? 'platform'} ${humanise(e.alarm_type)}${d.note ? ` · “${String(d.note)}”` : ''}`,
                by: e.actor ?? undefined });
    }
    if (inc.closing_note_at) {
      ev.push({ t: ms(inc.closing_note_at), kind: 'action', title: 'Closing note written',
                by: inc.closing_note_by ?? undefined });
    }
    for (const f of inc.findings) {
      ev.push({ t: ms(f.first_seen), kind: 'finding', title: f.device_name, sub: f.summary,
                group: f.detector_id, label: `${f.detector_name ?? f.detector_id} anomalies` });
    }
    if (inc.resolved_at) {
      ev.push({ t: ms(inc.resolved_at), kind: 'phase', title: 'Resolved',
                sub: `after ${duration(t0, ms(inc.resolved_at))}` });
    }
    ev.sort((x, y) => x.t - y.t);
    return buildRows(ev);
  }, [inc, t0, shape]);

  const rootT = root ? ms(root.first_seen) : NaN;
  // Cause to FIRST CONSEQUENCE. It was cause to whatever came next, which on
  // a plant failure is the second chiller five seconds later.
  const firstAfter = root ? rows.find((r) => r.t > rootT && (r.kind === 'member' || r.kind === 'folded')) : undefined;
  const total = inc.alarm_total ?? inc.alarms.length;

  const LIMIT = 40;
  // "Show all 44 rows" under 40 of them is a click for four lines.
  const SLACK = 12;
  const seen = rows.filter((r) => (
    view === 'causes' ? CAUSE_KINDS.has(r.kind)
      : view === 'actions' ? ACTION_KINDS.has(r.kind)
        : view === 'noclears' ? r.kind !== 'clear'
          : true));
  const ordered = order === 'newest' ? [...seen].reverse() : seen;
  const capped = ordered.length > LIMIT + SLACK;
  const shown = showAll || !capped ? ordered : ordered.slice(0, LIMIT);
  const toggle = (k: string) => setOpened((prev) => {
    const n = new Set(prev);
    if (n.has(k)) n.delete(k); else n.add(k);
    return n;
  });
  const roleWord = (kind: EvKind, sev?: string) =>
    (kind === 'clear' ? 'cleared' : kind === 'phase' ? '' : (ROLE_WORD[kind] ?? kind))
    + (sev && kind !== 'clear' ? ` · ${sevWord(sev)}` : '');
  // How long into the incident: what shows how fast it spread.
  const into = (t: number) => (t - t0 >= 1000 ? `+${duration(t0, t)}` : '');

  let lastDay = '';
  return (
    <aside className="dv-card ip-rail" aria-label="Timeline">
      <h3>Timeline<span className="lead">{rows.length} {rows.length === 1 ? 'row' : 'rows'}, {total.toLocaleString()} conditions</span></h3>
      {total > inc.alarms.length && (
        <p className="ip-hint">Built from the first {inc.alarms.length.toLocaleString()} of {total.toLocaleString()} conditions: later ones are not on it.</p>
      )}

      <div className="ip-tl-controls">
        <Seg label="Timeline order" value={order} onChange={(v) => { setOrder(v); setShowAll(false); }}
             options={[{ key: 'newest', label: 'Newest' }, { key: 'oldest', label: 'Oldest' }]} />
        <Seg label="Timeline rows" value={view} onChange={(v) => { setView(v); setShowAll(false); }} options={TL_VIEWS} />
      </div>

      {shown.length === 0 && (
        <p className="dv-empty">
          {view === 'actions' ? 'Nobody has acted on this incident yet.' : 'Nothing of this kind on the timeline.'}
        </p>
      )}
      <ol className="ip-tl">
        {shown.map((r) => {
          const iso = new Date(r.t).toISOString();
          const day = dayOf(iso);
          const dayRow = day !== lastDay;
          lastDay = day;
          const leadHere = firstAfter === r;
          const isOpen = opened.has(r.key);
          const one = r.one;
          return (
            <li key={r.key} className={`ip-ev is-${r.kind}${r.severity ? ` sev-${sevWord(r.severity)}` : ''}${r.wave ? ' is-wave' : ''}`}>
              {dayRow && <span className="ip-day">{day}</span>}
              {leadHere && <span className="ip-lead">first consequence {duration(rootT, r.t)} after the cause</span>}
              <span className="ip-ev-t">{clock(iso)}{into(r.t) && <span className="ip-ev-into">{into(r.t)}</span>}</span>
              <span className="ip-ev-dot" aria-hidden />
              <span className="ip-ev-body">
                {r.wave ? (
                  <>
                    <button type="button" className="linklike ip-ev-title" aria-expanded={isOpen} onClick={() => toggle(r.key)}>
                      {r.kind === 'finding' ? `${r.wave.length} anomalies` : waveCount(r.wave)}{r.kind === 'clear' ? ' cleared' : ''}
                      <span className="ip-ev-span"> over {duration(r.wave[0].t, r.wave[r.wave.length - 1].t)}</span>
                    </button>
                    {r.sub && <span className="ip-ev-sub">{r.sub}</span>}
                    <span className="ip-ev-role">{r.t < rootT && r.kind !== 'clear' ? 'before the cause · ' : ''}{roleWord(r.kind, r.severity)}</span>
                    {isOpen && (
                      <ul className="ip-wave">
                        {r.wave.map((e) => (
                          <li key={`${e.alarmId}-${e.t}`}>
                            <span className="ip-ev-t">{clock(new Date(e.t).toISOString())}</span>
                            {e.alarmId
                              ? <button type="button" className="linklike" onClick={() => onAlarm(e.alarmId!)}>{e.title}</button>
                              : <span>{e.title}</span>}
                            {e.group && e.sub && <span className="ip-wave-sub">{e.sub}</span>}
                          </li>
                        ))}
                      </ul>
                    )}
                  </>
                ) : one && (
                  <>
                    {one.alarmId
                      ? <button type="button" className="linklike ip-ev-title" onClick={() => onAlarm(one.alarmId!)}>{one.title}</button>
                      : <span className="ip-ev-title">{one.title}</span>}
                    {one.sub && <span className="ip-ev-sub">{one.sub}</span>}
                    <span className="ip-ev-role">
                      {r.kind === 'action' ? `by ${one.by ?? 'an operator'}`
                        : one.roleText ? `${one.roleText}${r.severity ? ` · ${sevWord(r.severity)}` : ''}`
                          : roleWord(r.kind, r.severity)}
                    </span>
                  </>
                )}
              </span>
            </li>
          );
        })}
      </ol>
      {capped && (
        <div className="ip-tl-foot">
          <button type="button" className="linklike" onClick={() => setShowAll((v) => !v)}>
            {showAll ? 'Show fewer' : `Show all ${ordered.length} rows`}
          </button>
        </div>
      )}
    </aside>
  );
}

// ---------------------------------------------------------------- tables

/** One facet as the segmented strip every other filter wears: an ALL cell
 *  first (pressed when nothing else is, and the way to clear), the count in
 *  each cell, cells in a strip combining as OR and strips as AND. The counts
 *  are of the whole incident, so a pressed cell can be compared with its
 *  neighbours. */
function FacetStrip({ label, entries, on, onChange }: {
  label: string; entries: { key: string; label: string; n: number }[];
  on: string[]; onChange: (next: string[]) => void;
}) {
  const shown = entries.filter((e) => e.n > 0 || on.includes(e.key));
  if (shown.length < 2) return null;
  const toggle = (k: string) => onChange(on.includes(k) ? on.filter((x) => x !== k) : [...on, k]);
  return (
    <div className="ip-facet">
      <span className="ip-facet-k">{label}</span>
      <div className="seg ip-seg" role="group" aria-label={`${label} filter`}>
        <button type="button" className={on.length === 0 ? 'active' : ''} aria-pressed={on.length === 0}
                onClick={() => onChange([])}>All</button>
        {shown.map((e) => (
          <button key={e.key} type="button" className={on.includes(e.key) ? 'active' : ''}
                  aria-pressed={on.includes(e.key)} onClick={() => toggle(e.key)}>
            {e.label}<span className="n">{e.n.toLocaleString()}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

/** An alarm's state as the two facts it is: has anybody answered, and is it
 *  still true. */
const alarmState = (a: AnomalyIncidentAlarm) =>
  (a.state === 'CLEARED' ? 'cleared' : a.state === 'ACKNOWLEDGED' ? 'acknowledged' : 'unacknowledged');
const STATE_WORD: Record<string, string> = {
  unacknowledged: 'Unacknowledged', acknowledged: 'Acknowledged', cleared: 'Returned to normal',
};

/** A row's part in the incident, in words: a machine's second trip is
 *  "tripped again", not a second cause. */
const partOf = (a: AnomalyIncidentAlarm) => (a.again ? 'tripped again' : (ROLE_WORD[a.role] ?? a.role));

/** A row's state, with the time that goes with it and what a bare word
 *  drops. On a resolved incident every row read "Returned to normal": true,
 *  the same on every line, and silent about when it ended, whether anybody
 *  had acknowledged it, and - for a condition the incident let go of while
 *  it was still open - where it went. */
function stateOf(a: AnomalyIncidentAlarm): { what: string; more?: string } {
  // The clock alone when it ended the day it began; the date too otherwise.
  const at = (iso: string) => (dayOf(iso) === dayOf(a.first_seen) ? clock(iso) : stamp(iso));
  const acked = a.acknowledged_at
    ? `acknowledged${a.acknowledged_by ? ` by ${a.acknowledged_by}` : ''}` : undefined;
  if (a.role === 'released') {
    const to = a.released_to ? `to ${a.released_to}` : 'to stand on its own';
    return { what: `Released${a.released_at ? ` ${at(a.released_at)}` : ''}`,
             more: a.cleared_at ? `${to}; returned to normal ${at(a.cleared_at)}` : `${to}; still open` };
  }
  if (a.cleared_at) return { what: `Returned to normal ${at(a.cleared_at)}`, more: acked };
  return { what: STATE_WORD[alarmState(a)],
           more: a.state === 'ACKNOWLEDGED' && a.acknowledged_by ? `by ${a.acknowledged_by}` : undefined };
}

type AlarmSort = 'severity' | 'device' | 'alarm' | 'room' | 'raised' | 'lasted';

function AlarmTable({ inc, onAlarm }: {
  inc: AnomalyIncidentDetail;
  onAlarm: (id: string) => void;
}) {
  const [states, setStates] = useState<string[]>([]);
  // Alarm or alert is a column, not a filter: severity, room and device
  // type are what an operator narrows by.
  const [classes] = useState<string[]>([]);
  const [sevs, setSevs] = useState<string[]>([]);
  const [roles, setRoles] = useState<string[]>([]);
  const [room, setRoom] = useState('');
  const [kind, setKind] = useState('');
  const [text, setText] = useState('');
  const [sort, setSort] = useState<AlarmSort>('severity');
  const [dir, setDir] = useState<1 | -1>(1);
  const now = Date.now();
  const lasted = (a: AnomalyIncidentAlarm) => (a.cleared_at ? ms(a.cleared_at) : now) - ms(a.first_seen);
  const cls = (a: AnomalyIncidentAlarm) => (a.response_class === 'alert' ? 'alert' : 'alarm');

  const all = inc.alarms;
  const count = (f: (a: AnomalyIncidentAlarm) => string) => {
    const n: Record<string, number> = {};
    for (const a of all) n[f(a)] = (n[f(a)] ?? 0) + 1;
    return n;
  };
  const nState = count(alarmState);
  const nSev = count((a) => a.severity); const nRole = count((a) => a.role);
  const roomsIn = [...new Set(all.map((a) => a.room_name ?? ''))].filter(Boolean).sort();
  const kindsIn = [...new Set(all.map((a) => a.device_type))].sort();
  // A room or a kind the incident no longer holds is cleared, never shown empty.
  useEffect(() => { if (room && !roomsIn.includes(room)) setRoom(''); }, [room, roomsIn]);
  useEffect(() => { if (kind && !kindsIn.includes(kind)) setKind(''); }, [kind, kindsIn]);

  const q = text.trim().toLowerCase();
  const items = useMemo(() => {
    const pick = (a: AnomalyIncidentAlarm): string | number => (
      sort === 'device' ? a.device_name.toLowerCase()
        : sort === 'alarm' ? a.alarm_type
          : sort === 'room' ? (a.room_name ?? '').toLowerCase()
            : sort === 'raised' ? a.first_seen
              : sort === 'lasted' ? lasted(a)
                : (SEV_RANK[a.severity] ?? 9));
    return all
      .filter((a) => !states.length || states.includes(alarmState(a)))
      .filter((a) => !classes.length || classes.includes(cls(a)))
      .filter((a) => !sevs.length || sevs.includes(a.severity))
      .filter((a) => !roles.length || roles.includes(a.role))
      .filter((a) => !room || a.room_name === room)
      .filter((a) => !kind || a.device_type === kind)
      .filter((a) => !q || a.device_name.toLowerCase().includes(q)
        || humanise(a.alarm_type).toLowerCase().includes(q))
      .sort((a, b) => {
        const l = pick(a); const r = pick(b);
        if (l === r) return a.first_seen.localeCompare(b.first_seen);
        return (l < r ? -1 : 1) * dir;
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inc, states, classes, sevs, roles, room, kind, q, sort, dir]);
  const { rows, foot } = usePaged(items, { noun: 'conditions' });
  const total = inc.alarm_total ?? all.length;

  const head = (k: AlarmSort, label: string) => (
    <th>
      <button type="button" className={`sort ${sort === k ? 'on' : ''}`}
              aria-sort={sort === k ? (dir === 1 ? 'ascending' : 'descending') : 'none'}
              onClick={() => { if (sort === k) setDir((d) => (d === 1 ? -1 : 1)); else { setSort(k); setDir(k === 'lasted' ? -1 : 1); } }}>
        {label}<span aria-hidden>{sort === k ? (dir === 1 ? ' ↑' : ' ↓') : ''}</span>
      </button>
    </th>
  );
  const download = () => {
    const cell = (v: unknown) => { const s = String(v ?? ''); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
    const lines = [['Device', 'Device type', 'Room', 'Condition', 'Instance', 'Class', 'Severity', 'State',
                    'Part', 'Raised', 'Cleared', 'Lasted (s)'].join(',')];
    for (const a of items) {
      lines.push([a.device_name, a.device_type, a.room_name ?? '', humanise(a.alarm_type), a.instance,
                  cls(a), a.severity,
                  [stateOf(a).what, stateOf(a).more].filter(Boolean).join(' - '), partOf(a),
                  a.first_seen, a.cleared_at ?? '', Math.round(lasted(a) / 1000)].map(cell).join(','));
    }
    const url = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/csv' }));
    const el = document.createElement('a');
    el.href = url; el.download = `incident-${inc.id.slice(0, 8)}-conditions.csv`; el.click();
    URL.revokeObjectURL(url);
  };

  return (
    <section>
      <h3>Conditions in this incident
        <span className="lead">
          {items.length.toLocaleString()} of {total.toLocaleString()}
          {total > all.length ? ` · the first ${all.length.toLocaleString()} are listed` : ''}
        </span>
      </h3>
      <div className="ip-facets">
        <FacetStrip label="State" on={states} onChange={setStates}
                    entries={['unacknowledged', 'acknowledged', 'cleared'].map((k) => ({ key: k, label: STATE_WORD[k], n: nState[k] ?? 0 }))} />
        <FacetStrip label="Severity" on={sevs} onChange={setSevs}
                    entries={Object.keys(nSev).sort((a, b) => (SEV_RANK[a] ?? 9) - (SEV_RANK[b] ?? 9)).map((k) => ({ key: k, label: sevWord(k), n: nSev[k] }))} />
        <FacetStrip label="Part" on={roles} onChange={setRoles}
                    entries={['root', 'peer', 'member', 'folded', 'released'].map((k) => ({ key: k, label: ROLE_WORD[k], n: nRole[k] ?? 0 }))} />
      </div>
      <div className="asset-panel-filters ip-selects">
        {roomsIn.length > 1 && (
          <select value={room} onChange={(e) => setRoom(e.target.value)} aria-label="Room">
            <option value="">All rooms</option>
            {roomsIn.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
        )}
        {kindsIn.length > 1 && (
          <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Device type">
            <option value="">All device types</option>
            {kindsIn.map((k) => <option key={k} value={k}>{humanise(k)}</option>)}
          </select>
        )}
        <input type="search" value={text} onChange={(e) => setText(e.target.value)}
               placeholder="Device or condition" aria-label="Search device or condition" />
        <button type="button" className="dv-act ip-export" onClick={download} disabled={items.length === 0}>
          <ActionGlyph kind="open" />Export CSV
        </button>
      </div>
      {items.length === 0 ? <p className="dv-empty">Nothing in this incident matches these filters.</p> : (
        <div className="table-frame">
          <table className="ip-table">
            <thead>
              <tr>
                {head('severity', 'Severity')}<th>Class</th>{head('device', 'Device')}{head('room', 'Room')}
                {head('alarm', 'Condition')}<th>State</th><th>Part</th>
                {head('raised', 'Raised')}{head('lasted', 'Lasted')}
              </tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.id} className={a.cleared_at ? 'is-cleared' : ''}>
                  <td><span className={`chip ${sevClass(a.severity)}`}><span className="dot" aria-hidden />{sevWord(a.severity)}</span></td>
                  <td><span className={`cls-pill ${cls(a)}`}>{cls(a) === 'alert' ? 'ALERT' : 'ALARM'}</span></td>
                  <td><Link to={`/devices/${a.device_id}`}>{a.device_name}</Link><span className="muted"> {humanise(a.device_type)}</span></td>
                  <td className="muted">{a.room_name ?? '—'}</td>
                  <td><button type="button" className="linklike" onClick={() => onAlarm(a.id)}>{humanise(a.alarm_type)}</button>{part(a.instance) && <span className="muted">{part(a.instance)}</span>}</td>
                  <td>
                    {stateOf(a).what}
                    {stateOf(a).more && <span className="muted"> · {stateOf(a).more}</span>}
                  </td>
                  <td><span className={`ip-role is-${a.again ? 'again' : a.role}`}>{partOf(a)}</span></td>
                  <td className="num">{stamp(a.first_seen)}</td>
                  <td className="num">{duration(ms(a.first_seen), a.cleared_at ? ms(a.cleared_at) : now)}{a.cleared_at ? '' : ' so far'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {foot}
    </section>
  );
}

function FindingTable({ inc, onAlarm }: { inc: AnomalyIncidentDetail; onAlarm: (id: string) => void }) {
  const rows = [...inc.findings].sort((a, b) => a.first_seen.localeCompare(b.first_seen));
  const { rows: page, foot } = usePaged(rows, { noun: 'anomalies' });
  if (rows.length === 0) {
    return (
      <section>
        <h3>Anomalies</h3>
        <p className="dv-empty">No detector flagged anything beyond the alarms: nothing was reading oddly before or during this incident.</p>
      </section>
    );
  }
  // Did analysis see it coming? The earliest finding against the incident's start.
  const lead = ms(inc.opened_at) - ms(rows[0].first_seen);
  const fig = (v: number | null | undefined) => (v == null ? '—' : String(Math.round(v * 10) / 10));
  return (
    <section>
      <h3>Anomalies on the same chain<span className="lead">{rows.length}</span></h3>
      <p className="ip-lede">
        {lead > 60_000
          ? <><b>Flagged {duration(0, lead)} before the incident opened</b>: {rows[0].detector_name ?? rows[0].detector_id} on {rows[0].device_name} was reading abnormally first.</>
          : 'Nothing was flagged ahead of the incident: these readings turned abnormal as it unfolded.'}
      </p>
      <div className="table-frame">
        <table className="ip-table">
          <thead><tr><th>What was checked</th><th>Device</th><th>What it saw</th><th>Expected</th><th>Observed</th><th>State</th><th>First seen</th><th>Last seen</th></tr></thead>
          <tbody>
            {page.map((f) => (
              <tr key={f.id} className={ms(f.first_seen) < ms(inc.opened_at) ? 'is-early' : ''}>
                <td>{f.detector_name ?? f.detector_id}<span className="muted"> {f.detector_name ? f.detector_id : ''}</span></td>
                <td><Link to={`/devices/${f.device_id}`}>{f.device_name}</Link></td>
                <td>
                  {f.alarm_id
                    ? <button type="button" className="linklike" onClick={() => onAlarm(f.alarm_id!)}>{f.summary}</button>
                    : f.summary}
                  {ms(f.first_seen) < ms(inc.opened_at) && <span className="ip-early">before the incident</span>}
                </td>
                <td className="num">{fig(f.expected)}</td>
                <td className="num">{fig(f.observed)}</td>
                <td>{f.state === 'open' ? 'Still abnormal' : f.state === 'resolved' ? 'Back to normal' : humanise(f.state)}</td>
                <td className="num">{stamp(f.first_seen)}</td>
                <td className="num">{stamp(f.last_seen)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {foot}
    </section>
  );
}

/** What was done to the alarms that stand for the incident, in words. */
function logLine(e: NonNullable<AnomalyIncidentDetail['record']>['log'][number]): { what: string; more?: string } {
  const d = (e.detail ?? {}) as Record<string, unknown>;
  const sev = (e.severity ?? '').toLowerCase();
  switch (e.action) {
    case 'raised': return { what: `Raised at ${sev}` };
    case 'escalated': return { what: `Escalated to ${sev}` };
    case 'deescalated': return { what: `Lowered to ${sev}` };
    case 'acknowledged': return { what: 'Acknowledged', more: d.note ? `“${String(d.note)}”` : undefined };
    case 'shelved': return { what: 'Shelved', more: d.note ? `“${String(d.note)}”` : undefined };
    case 'unshelved': return { what: 'Returned from the shelf' };
    case 'cleared': return { what: 'Cleared', more: d.reason ? String(d.reason) : undefined };
    default: return { what: humanise(e.action) };
  }
}

function RecordCard({ inc }: { inc: AnomalyIncidentDetail }) {
  const qc = useQueryClient();
  const rec = inc.record;
  const ev = inc.evidence;
  const open = inc.state === 'open';
  const t0 = ms(inc.opened_at);
  const span = (iso?: string | null) => (iso ? duration(t0, ms(iso)) : null);
  const [editing, setEditing] = useState(false);
  const [note, setNote] = useState(inc.closing_note ?? '');
  const save = useMutation({
    mutationFn: () => api.setIncidentNote(inc.id, note),
    onSuccess: () => { setEditing(false); qc.invalidateQueries({ queryKey: ['anomaly-incident', inc.id] }); },
  });
  // The same figure the timeline's chart and Peak marker show.
  const largest = useMemo(
    () => incidentShape(inc, inc.resolved_at ? ms(inc.resolved_at) : Date.now()).peak, [inc]);
  const automatic = (a?: string | null) => !a || a === 'system' || a === 'device' || a === 'correlation';
  const who = (a?: string | null) => (a === 'device' ? 'the device' : automatic(a) ? 'automatic' : a);
  const byPeople = (rec?.log ?? []).filter((e) => !automatic(e.actor));
  const bySystem = (rec?.log ?? []).filter((e) => automatic(e.actor));
  const logRow = (e: NonNullable<AnomalyIncidentDetail['record']>['log'][number], i: number) => {
    const l = logLine(e);
    // The alarm that stands for the incident is "the incident" to a reader.
    const what = /cascade/i.test(e.alarm_type ?? '') ? 'the incident'
      : `${e.device_name ?? ''} ${humanise(e.alarm_type)}`.trim();
    return (
      <li key={i}>
        <time dateTime={e.ts}>{stamp(e.ts)}</time>
        <span className="ip-log-what"><b>{l.what}</b> · {what}</span>
        <span className="ip-log-by">{who(e.actor)}</span>
        {l.more && <span className="ip-log-more">{l.more}</span>}
      </li>
    );
  };
  const facts: [string, string][] = [
    ['Incident id', inc.id],
    ['Identity key', inc.root_key],
    ['Level', inc.tier],
    ['Cause alarm id', inc.root_alarm_id ?? '—'],
    ['Cause device id', inc.root_device_id ?? '—'],
    ['Datacenter id', inc.datacenter_id ?? '—'],
    ['Room id', inc.room_id ?? '—'],
    ['Correlator', ev.v_l5 != null ? `L5 v${String(ev.v_l5)}` : '—'],
  ];
  const tile = (value: string | null, label: string, pending: string) => (
    <div className="dv-tile no-glyph"><b>{value ?? '—'}</b><span>{value ? label : pending}</span></div>
  );
  return (
    <section>
      <h3>Record<span className="lead">how it was answered, and what was learned</span></h3>

      {/* The intervals a site reviews its response by. Each is measured from
          the moment the incident opened. */}
      <div className="dv-band ip-record-band">
        {tile(span(rec?.acknowledged_at), `to acknowledge${rec?.acknowledged_by ? ` · ${rec.acknowledged_by}` : ''}`, 'not acknowledged')}
        {tile(span(rec?.cause_cleared_at), 'until the cause was restored', 'cause not restored')}
        {tile(open ? null : span(inc.resolved_at), 'to full recovery', 'still open')}
        <div className="dv-tile no-glyph"><b>{sevWord(ev.peak ?? ev.worst ?? 'INFO')}</b><span>worst it reached</span></div>
        <div className="dv-tile no-glyph"><b>{largest.toLocaleString()}</b><span>conditions open at its largest</span></div>
      </div>

      <h4 className="ip-h4">Closing note</h4>
      {!editing && (
        inc.closing_note
          ? <>
              <p className="ip-quote ip-note">{inc.closing_note}</p>
              <p className="ip-hint">
                {inc.closing_note_by ?? 'An operator'}, {stamp(inc.closing_note_at)}
                {atLeast('operator') && <> · <button type="button" className="linklike" onClick={() => { setNote(inc.closing_note ?? ''); setEditing(true); }}>Edit</button></>}
              </p>
            </>
          : <p className="dv-empty">
              No closing note yet: the confirmed cause and what was done about it.
              {atLeast('operator') && <> <button type="button" className="linklike" onClick={() => setEditing(true)}>Write it</button></>}
            </p>
      )}
      {editing && (
        <form className="ip-note-form" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={4} maxLength={4000} autoFocus
                    aria-label="Closing note"
                    placeholder="What the cause turned out to be, what was done, and what should change so it does not happen again" />
          <div className="dv-tools">
            <button type="submit" className="dv-act ip-primary" disabled={save.isPending}>
              {save.isPending ? 'Saving…' : 'Save note'}
            </button>
            <button type="button" className="dv-act" onClick={() => setEditing(false)}>Cancel</button>
          </div>
          {save.error && <Notice tone="error">{String((save.error as Error).message)}</Notice>}
        </form>
      )}

      {/* What people did, apart from what the alarms did by themselves: under
          one heading the list was every raise and clear, by "the platform",
          and not one thing a person had done. */}
      <h4 className="ip-h4">What was done</h4>
      {byPeople.length > 0 ? (
        <ol className="ip-log">{byPeople.map(logRow)}</ol>
      ) : (
        <p className="dv-empty">
          {open ? 'No one has acknowledged or shelved it yet.'
            : 'No one acknowledged or shelved it; it cleared by itself.'}
        </p>
      )}
      {bySystem.length > 0 && (
        <details className="ip-fold">
          <summary>When its alarms were raised and cleared ({bySystem.length})</summary>
          <ol className="ip-log">{bySystem.map(logRow)}</ol>
        </details>
      )}

      <h4 className="ip-h4">This machine before</h4>
      {rec && rec.earlier.length > 0 ? (
        <>
          <p className="ip-lede">
            {rec.earlier_30d > 0
              ? <><b>{rec.earlier_30d} earlier {rec.earlier_30d === 1 ? 'incident' : 'incidents'} in the 30 days before this one</b> led by {inc.root_device_name}.</>
              : <>No incident in the 30 days before this one; the last led by {inc.root_device_name} was {stamp(rec.earlier[0].opened_at)}.</>}
          </p>
          <ul className="ip-peers">
            {rec.earlier.map((p) => (
              <li key={p.id}>
                <Link to={`/incidents/${p.id}`}>{p.title}</Link>
                <span className="muted">{stamp(p.opened_at)}{p.resolved_at ? ` · lasted ${duration(ms(p.opened_at), ms(p.resolved_at))}` : ' · still open'}</span>
              </li>
            ))}
          </ul>
        </>
      ) : <p className="dv-empty">The first incident on record led by {inc.root_device_name ?? 'this machine'}.</p>}

      {/* Ids and the correlator's version: for whoever supports the system. */}
      {atLeast('admin') && <details className="ip-fold">
        <summary>Technical details</summary>
        {inc.summary && <p className="ip-lede">{inc.summary}</p>}
        <dl className="dv-facts">
          {facts.map(([k, v]) => (
            <div key={k} className="dv-fact"><dt className="k">{k}</dt><dd className="v mono">{v}</dd></div>
          ))}
        </dl>
      </details>}
    </section>
  );
}
