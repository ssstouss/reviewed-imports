import { useCallback, useEffect, useMemo, useReducer, useState } from 'react';
import { ApiError, CATEGORIES, ConflictError, createClient, type Client, type Draft, type Job } from './api';
import { initial, reducer } from './state';

const REVIEWER_KEY = 'reviewed-imports:reviewer';

export function App({ client: injected }: { client?: Client }) {
  const [reviewer, setReviewer] = useState(() => localStorage.getItem(REVIEWER_KEY) ?? '');
  const client = useMemo(() => injected ?? createClient('/api', () => localStorage.getItem(REVIEWER_KEY) ?? ''), [injected]);
  const [state, dispatch] = useReducer(reducer, initial);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [drafts, recent] = await Promise.all([client.drafts(), client.jobs()]);
      dispatch({ type: 'loaded', drafts });
      setJobs(recent);
      setLoadError(null);
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : String(error));
    }
  }, [client]);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), 3000);
    return () => clearInterval(timer);
  }, [refresh]);

  async function act(draft: Draft, run: () => Promise<Draft>) {
    dispatch({ type: 'busy', id: draft.id });
    try {
      dispatch({ type: 'updated', draft: await run() });
    } catch (error) {
      if (error instanceof ConflictError) dispatch({ type: 'conflict', current: error.current, text: error.message });
      else dispatch({ type: 'failed', id: draft.id, text: error instanceof Error ? error.message : 'Request failed' });
    }
  }

  async function bulkApprove() {
    const chosen = state.drafts.filter(d => state.selected.has(d.id));
    const result = await client.bulkApprove(chosen);
    dispatch({ type: 'bulkDone', ...result });
    void refresh();
  }

  const canAct = reviewer.trim().length > 0;

  return (
    <main>
      <header className="top">
        <div>
          <h1>Review queue</h1>
          <p className="muted">Machine drafts wait here. Nothing reaches the catalog until a reviewer approves it.</p>
        </div>
        <label className="reviewer">
          Reviewing as
          <input value={reviewer} placeholder="your name" onChange={e => { setReviewer(e.target.value); localStorage.setItem(REVIEWER_KEY, e.target.value); }} />
        </label>
      </header>

      <ImportForm client={client} onSubmitted={refresh} />
      <JobList jobs={jobs} />

      {loadError && <p className="banner error" role="alert">Could not load the queue: {loadError}</p>}

      <section aria-labelledby="queue-title">
        <div className="queue-head">
          <h2 id="queue-title">{state.drafts.length} drafts awaiting review</h2>
          <button disabled={!canAct || state.selected.size === 0} onClick={() => void bulkApprove()}>
            Approve selected ({state.selected.size})
          </button>
        </div>
        {!canAct && <p className="banner">Enter your name to review. Decisions are recorded against it.</p>}
        <table>
          <thead>
            <tr>
              <th><input type="checkbox" aria-label="Select all" checked={state.drafts.length > 0 && state.selected.size === state.drafts.length} onChange={() => dispatch({ type: 'toggleAll' })} /></th>
              <th>Title</th><th>Category</th><th>Confidence</th><th>Attributes</th><th />
            </tr>
          </thead>
          <tbody>
            {state.drafts.map(draft => (
              <DraftRow
                key={draft.id}
                draft={draft}
                selected={state.selected.has(draft.id)}
                busy={state.busy.has(draft.id)}
                notice={state.notices[draft.id]?.text}
                canAct={canAct}
                onToggle={() => dispatch({ type: 'toggle', id: draft.id })}
                onEdit={edit => act(draft, () => client.edit(draft, edit))}
                onApprove={() => act(draft, () => client.approve(draft))}
                onReject={() => act(draft, () => client.reject(draft))}
              />
            ))}
          </tbody>
        </table>
        {state.drafts.length === 0 && !loadError && <p className="empty">The queue is empty. Submit some URLs above.</p>}
      </section>
    </main>
  );
}

function DraftRow(props: {
  draft: Draft; selected: boolean; busy: boolean; notice?: string; canAct: boolean;
  onToggle: () => void; onEdit: (e: { title?: string; category?: Draft['category'] }) => void;
  onApprove: () => void; onReject: () => void;
}) {
  const { draft } = props;
  const [title, setTitle] = useState(draft.title);
  useEffect(() => setTitle(draft.title), [draft.title, draft.version]);
  const saveTitle = () => { if (title.trim() && title !== draft.title) props.onEdit({ title: title.trim() }); };
  const pct = Math.round(draft.confidence * 100);

  return (
    <>
      <tr className={draft.low_confidence ? 'low' : undefined} aria-busy={props.busy}>
        <td><input type="checkbox" aria-label={`Select ${draft.title}`} checked={props.selected} onChange={props.onToggle} /></td>
        <td>
          <input className="title" aria-label="Title" value={title} disabled={!props.canAct || props.busy}
            onChange={e => setTitle(e.target.value)} onBlur={saveTitle} onKeyDown={e => e.key === 'Enter' && saveTitle()} />
          <a className="source" href={draft.source_url} target="_blank" rel="noreferrer">{draft.source_url}</a>
        </td>
        <td>
          <select aria-label="Category" value={draft.category} disabled={!props.canAct || props.busy}
            onChange={e => props.onEdit({ category: e.target.value as Draft['category'] })}>
            {CATEGORIES.map(c => <option key={c}>{c}</option>)}
          </select>
        </td>
        <td>
          <span className="confidence" title={`${draft.model}`}><span style={{ width: `${pct}%` }} /></span> {pct}%
          {draft.low_confidence && <span className="flag">check</span>}
        </td>
        <td className="attrs">{Object.entries(draft.attributes).map(([k, v]) => <span key={k}>{k}: {v}</span>)}</td>
        <td className="actions">
          <button disabled={!props.canAct || props.busy} onClick={props.onApprove}>Approve</button>
          <button className="secondary" disabled={!props.canAct || props.busy} onClick={props.onReject}>Reject</button>
        </td>
      </tr>
      {props.notice && <tr className="notice"><td /><td colSpan={5} role="status">{props.notice}</td></tr>}
    </>
  );
}

function ImportForm({ client, onSubmitted }: { client: Client; onSubmitted: () => Promise<void> }) {
  const [text, setText] = useState('');
  const [message, setMessage] = useState<string | null>(null);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const urls = text.split(/\s+/).filter(Boolean);
    if (!urls.length) return;
    try {
      const result = await client.submit(urls);
      setMessage(`Queued ${result.created} new, ${result.jobs.length - result.created} already known.`);
      setText('');
      await onSubmitted();
    } catch (error) {
      setMessage(error instanceof ApiError && error.status === 429 ? 'Import budget used up. Try again in a minute.' : String(error instanceof Error ? error.message : error));
    }
  }
  return (
    <form className="import" onSubmit={submit}>
      <label htmlFor="urls">Product URLs, one per line</label>
      <textarea id="urls" rows={3} value={text} onChange={e => setText(e.target.value)} placeholder="https://shop.example/items/wool-coat" />
      <button type="submit">Queue import</button>
      {message && <p role="status" className="muted">{message}</p>}
    </form>
  );
}

function JobList({ jobs }: { jobs: Job[] }) {
  if (!jobs.length) return null;
  return (
    <details className="jobs">
      <summary>Recent jobs ({jobs.filter(j => j.status === 'failed').length} failed)</summary>
      <ul>
        {jobs.map(j => (
          <li key={j.id}><span className={`status ${j.status}`}>{j.status}</span> {j.source_url}
            {j.attempts > 1 && <span className="muted"> · attempt {j.attempts}</span>}
            {j.last_error && <span className="muted"> · {j.last_error}</span>}
          </li>
        ))}
      </ul>
    </details>
  );
}
