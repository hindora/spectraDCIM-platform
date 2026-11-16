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

import { useEffect } from 'react';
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

/** Keep the tab in step with the route. `override` is for a screen that is
 *  not a route - the sign-in page sits on whatever path was asked for. */
export function usePageTitle(override?: string) {
  const { pathname } = useLocation();
  const name = override ?? pageName(pathname);
  useEffect(() => {
    document.title = `${PRODUCT} - ${name}`;
  }, [name]);
}
