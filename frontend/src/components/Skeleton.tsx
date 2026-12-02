/** What stands in for figures that are on their way.
 *
 *  A reader who presses LAST HOUR and sees NOW's numbers under it has been
 *  told something untrue, and a small "updating" in the footer does not take
 *  it back. So a switch that has to wait shows skeletons where the old
 *  figures were, at the size the new ones will have. A background refresh of
 *  the same question is not a switch and changes nothing on screen.
 */
import { useEffect, useState } from 'react';

/** Switches answered sooner than this change straight over: a skeleton for a
 *  few frames is a flash, not information. */
const PATIENCE_MS = 150;

/** Whether to draw skeletons for a query: it has nothing yet, or what it
 *  holds answers the PREVIOUS question and the new answer is taking a while.
 *
 *  The query keeps `placeholderData: (prev) => prev`, so names, tabs and the
 *  drill the reader is in stay put while the figures are replaced. */
export function useSwitching(q: {
  isLoading: boolean; isPlaceholderData: boolean; isFetching: boolean;
}): boolean {
  const waiting = q.isPlaceholderData && q.isFetching;
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (!waiting) { setSlow(false); return; }
    const t = window.setTimeout(() => setSlow(true), PATIENCE_MS);
    return () => window.clearTimeout(t);
  }, [waiting]);
  return q.isLoading || (waiting && slow);
}

/** A line of text on its way. */
export function LineSkeleton({ width = '46%' }: { width?: number | string }) {
  return <span className="asset-skeleton sk-line" style={{ width }} role="status" aria-label="Loading" />;
}

/** A chart on its way, at the height it will have. */
export function ChartSkeleton({ height = 200 }: { height?: number }) {
  return <div className="asset-skeleton sk-chart" style={{ height }} role="status" aria-label="Loading the chart" />;
}

/** Table rows on their way, for inside a <tbody>: as many as were there, so
 *  the page under the table does not move, within reason. */
export function SkeletonRows({ rows = 6, cols, align }: {
  rows?: number; cols: number;
  /** Each column's cell class, so a figure's block sits where the figure will. */
  align?: (string | undefined)[];
}) {
  return (
    <>
      {Array.from({ length: Math.min(12, Math.max(1, rows || 6)) }, (_, i) => (
        <tr key={i} className="sk-row" aria-hidden="true">
          {Array.from({ length: cols }, (_, j) => (
            <td key={j} className={align?.[j]}>
              <span className="asset-skeleton" style={{ width: j === 0 ? '78%' : `${46 + ((i + j) % 3) * 10}%` }} />
            </td>
          ))}
        </tr>
      ))}
    </>
  );
}
