/** What the browser tab says: the product, then the page that is open.
 *
 *  "SpectraDCIM - Thermal". The product leads so a row of tabs reads as one
 *  application, and the page follows so two of them are tellable apart
 *  without clicking into either.
 *
 *  Named from the path in ONE place rather than by a hook in every page: a
 *  page added without a title then gets a sensible one from its path, where a
 *  per-page hook would leave the tab showing whatever the last page set.
 */

import { useEffect, useSyncExternalStore } from 'react';
import { useLocation } from 'react-router-dom';

export const PRODUCT = 'SpectraDCIM';

/** Longest prefix first: `/devices/42` has to meet its own row before the
 *  list's. Names are the ones the navigation uses, so the tab and the link
 *  that led to it agree. */
const PAGES: [prefix: string, name: string][] = [
  ['/devices/', 'Device'],
  ['/devices', 'Devices'],
  ['/racks/', 'Rack'],
  ['/racks', 'Racks'],
  ['/incidents/', 'Incident'],
  ['/incidents', 'Incidents'],
  ['/thermal', 'Thermal'],
  ['/power', 'Power'],
  ['/capacity', 'Capacity'],
  ['/connectivity', 'Network map'],
  ['/floorplan', 'Floor map'],
  ['/world', 'World map'],
  ['/assets', 'Assets'],
  ['/analytics', 'Analytics'],
  ['/platform', 'System status'],
  ['/settings', 'Settings'],
];

export function pageName(pathname: string): string {
  if (pathname === '/' || pathname === '') return 'Home';
  for (const [prefix, name] of PAGES) {
    if (pathname === prefix || pathname.startsWith(prefix.endsWith('/') ? prefix : `${prefix}/`)) {
      return name;
    }
  }
  // A page nobody listed: its first path segment, as a word.
  const seg = pathname.split('/').filter(Boolean)[0] ?? '';
  return seg ? seg.charAt(0).toUpperCase() + seg.slice(1).replace(/-/g, ' ') : 'Home';
}

/** Where the navigation can take you, for guessing what a mistyped address
 *  was meant to be. The top-level destinations only: a guess two levels down
 *  is a guess about a record, and those are not ours to make. */
const DESTINATIONS: [to: string, name: string][] = [
  ['/', 'Home'], ['/thermal', 'Thermal'], ['/power', 'Power'], ['/capacity', 'Capacity'],
  ['/connectivity', 'Network map'], ['/floorplan', 'Floor map'], ['/world', 'World map'],
  ['/assets', 'Assets'], ['/devices', 'Devices'], ['/racks', 'Racks'],
  ['/incidents', 'Incidents'], ['/analytics', 'Analytics'], ['/platform', 'System status'],
  ['/settings', 'Settings'],
];

/** Edits to turn one word into the other; a swap of two neighbours counts as
 *  one, because that is the commonest slip of the hand there is. */
function distance(a: string, b: string): number {
  const d: number[][] = [];
  for (let i = 0; i <= a.length; i++) {
    d.push(new Array<number>(b.length + 1).fill(0));
    d[i][0] = i;
  }
  for (let j = 1; j <= b.length; j++) d[0][j] = j;
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost);
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) {
        d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
      }
    }
  }
  return d[a.length][b.length];
}

/** The page an unknown address most likely meant, or nothing when no guess is
 *  good enough to print. `within` says the first segment was right and the
 *  rest was not - "/settings/nope" - so the section itself is the answer. */
export function suggestPage(pathname: string): { to: string; name: string; within: boolean } | null {
  const first = (pathname.split('/').filter(Boolean)[0] ?? '').toLowerCase();
  if (!first) return null;
  let best: { to: string; name: string; score: number } | null = null;
  for (const [to, name] of DESTINATIONS) {
    const word = to.slice(1) || 'home';
    if (word === first) return { to, name, within: true };
    // Also against the name on the link: "/network" for the Network map.
    const label = name.toLowerCase().split(' ').join('');
    // The start of a longer name is that name: "/network", "/floor", "/system".
    const stem = first.length >= 4 && (label.startsWith(first) || word.startsWith(first));
    const score = stem ? 0 : Math.min(distance(first, word), distance(first, label));
    if (!best || score < best.score) best = { to, name, score };
  }
  // Two slips in a long word, one in a short one. Looser than that and the
  // suggestion is a coincidence, which is worse than none.
  if (!best || best.score > (first.length >= 6 ? 2 : 1)) return null;
  return { to: best.to, name: best.name, within: false };
}

/** A page that knows better than its path: "Page not found" for an address
 *  that matched nothing, "Device not found" for one that matched a route but
 *  no record. Held outside React so the page that sets it and the shell that
 *  writes the tab agree without the order of their effects mattering. */
let override: string | null = null;
const listeners = new Set<() => void>();
function setOverride(next: string | null) {
  if (override === next) return;
  override = next;
  listeners.forEach((fn) => fn());
}
function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

export function useTitleOverride(name: string) {
  useEffect(() => {
    setOverride(name);
    return () => setOverride(null);
  }, [name]);
}

/** Keep the tab in step with the route. `fixed` is for a screen that is not
 *  a route - the sign-in page sits on whatever path was asked for. */
export function usePageTitle(fixed?: string) {
  const { pathname } = useLocation();
  const claimed = useSyncExternalStore(subscribe, () => override);
  const name = fixed ?? claimed ?? pageName(pathname);
  useEffect(() => {
    document.title = `${PRODUCT} - ${name}`;
  }, [name]);
}
