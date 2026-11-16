/** A page that cannot be shown, and what to do instead.
 *
 *  Three cases share one frame, because to the person looking at it they are
 *  one situation - "I asked for something and did not get it" - and each needs
 *  the same two answers: what was asked for, and where to go now.
 *
 *    NotFoundPage     the address matches no page: a typo, a dead bookmark.
 *    RecordNotFound   the page exists but the record does not: a device that
 *                     was removed, a link older than the thing it points at.
 *    ErrorBoundary    the page exists and broke while drawing.
 *
 *  Until this file an unknown address redirected to the home page without a
 *  word - indistinguishable from the app ignoring the click - and a component
 *  that threw took the whole application down to a white screen.
 *
 *  These are states of a PAGE. A load that failed inside a page that is
 *  otherwise standing is components/Notice.
 */

import { Component, type ErrorInfo, type ReactNode } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ApiError } from '../api/client';
import { PRODUCT, suggestPage, useTitleOverride } from '../lib/pageTitle';

/** True when the server said the record is not there. A malformed id (422) is
 *  the same answer to the person who followed the link: nothing lives here. */
export function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 422);
}

/** Devices, racks and incidents are keyed by UUID. An address carrying
 *  anything else - "/devices/42", a name pasted where the id goes - cannot
 *  match one, and the server does not answer those with a 404 (a 400 from one
 *  endpoint, a 500 from two), so it is settled here before asking. */
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function isUuid(id: string): boolean {
  return UUID.test(id);
}

function Frame({ title, children, actions }:
               { title: string; children: ReactNode; actions: ReactNode }) {
  return (
    <section className="page-state" aria-labelledby="page-state-title">
      <h1 id="page-state-title">{title}</h1>
      {children}
      <div className="page-state-actions">{actions}</div>
    </section>
  );
}

function BackButton() {
  const navigate = useNavigate();
  // A tab opened straight onto the bad address has nowhere to go back to.
  if (window.history.length <= 1) return null;
  return <button type="button" onClick={() => navigate(-1)}>Go back</button>;
}

/** The address as it was typed, with the part nothing matched marked the way a
 *  spell-checker marks a word - which is, most of the time, what it is. */
function Address({ pathname, knownDepth }: { pathname: string; knownDepth: number }) {
  const segs = pathname.split('/').filter(Boolean);
  const good = segs.slice(0, knownDepth);
  const bad = segs.slice(knownDepth);
  return (
    <p className="page-state-address">
      <span className="sr-only">Address asked for: </span>
      {good.map((s) => <span key={`g-${s}`}>/{s}</span>)}
      {bad.length > 0 && <>/<span className="page-state-miss">{bad.join('/')}</span></>}
    </p>
  );
}

export function NotFoundPage() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  useTitleOverride('Page not found');
  const hint = suggestPage(pathname);
  return (
    <Frame
      title="No page at this address"
      actions={<>
        <button type="button" className="primary" onClick={() => navigate('/')}>Go to Home</button>
        <BackButton />
      </>}
    >
      <Address pathname={pathname} knownDepth={hint?.within ? 1 : 0} />
      <p>
        {hint && !hint.within
          ? <>Did you mean <Link to={hint.to}>{hint.name}</Link>?</>
          : hint
            ? <>There is no such page in <Link to={hint.to}>{hint.name}</Link>.</>
            : 'The address may be mistyped, or the page may have moved.'}
      </p>
    </Frame>
  );
}

/** `kind` is the noun in the reader's words - "device", "rack" - and the list
 *  is where the others of its kind are, which is the useful place to land. */
export function RecordNotFound({ kind, id, listTo, listLabel }:
                               { kind: string; id?: string; listTo: string; listLabel: string }) {
  const navigate = useNavigate();
  useTitleOverride(`${kind.charAt(0).toUpperCase()}${kind.slice(1)} not found`);
  return (
    <Frame
      title={`No ${kind} with this ID`}
      actions={<>
        <button type="button" className="primary" onClick={() => navigate(listTo)}>{listLabel}</button>
        <BackButton />
      </>}
    >
      {id && (
        <p className="page-state-address">
          <span className="sr-only">ID asked for: </span>
          <span className="page-state-miss">{id}</span>
        </p>
      )}
      <p>It may have been removed, or the link is older than the record it points at.</p>
    </Frame>
  );
}

/** After a deploy the browser still holds the old index, and the code-split
 *  chunk it asks for is gone. That is not a fault in the page; a reload is the
 *  whole fix, so it gets its own words. */
function isStaleBuild(error: Error): boolean {
  return /dynamically imported module|Importing a module script failed|error loading dynamically/i
    .test(error.message);
}

interface BoundaryProps {
  /** Changes when the reader moves to another page, which clears the fault:
   *  one broken page must not hold the rest of the application hostage. */
  resetKey?: string;
  children: ReactNode;
}

/** Catches a render that threw. Mounted twice: inside the shell, so the top
 *  bar survives a broken page, and around the shell, for when it is the shell
 *  that broke. It uses plain links and no router hooks so it can stand in the
 *  second place, where there may be no working router to ask. */
export class ErrorBoundary extends Component<BoundaryProps, { error: Error | null; at: string }> {
  state = { error: null as Error | null, at: '' };

  static getDerivedStateFromError(error: unknown) {
    return {
      error: error instanceof Error ? error : new Error(String(error)),
      at: new Date().toISOString(),
    };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // The console is the only log a browser has; the stack is what whoever
    // is asked about this will want.
    console.error('page crashed', error, info.componentStack);
    document.title = `${PRODUCT} - Something went wrong`;
  }

  componentDidUpdate(prev: BoundaryProps) {
    if (this.state.error && prev.resetKey !== this.props.resetKey) {
      this.setState({ error: null, at: '' });
    }
  }

  render() {
    const { error, at } = this.state;
    if (!error) return this.props.children;
    const stale = isStaleBuild(error);
    return (
      <div className="page" role="alert">
        <Frame
          title={stale ? `${PRODUCT} has been updated` : 'This page stopped working'}
          actions={<>
            <button type="button" className="primary" onClick={() => window.location.reload()}>
              Reload page
            </button>
            {!stale && <a className="page-state-link" href="/">Go to Home</a>}
          </>}
        >
          {stale ? (
            <p>This tab is still on the previous version. Reload to load the new one.</p>
          ) : (
            <>
              <p>
                Something on it failed while it was being drawn. Monitoring is not
                affected, and the other pages still work. Reload to try again.
              </p>
              <details className="page-state-detail">
                <summary>Detail for your administrator</summary>
                <pre>{`${error.name}: ${error.message}\npage  ${window.location.pathname}\ntime  ${at}`}</pre>
              </details>
            </>
          )}
        </Frame>
      </div>
    );
  }
}
