import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConflictError, createClient, type Draft } from './api';
import { App } from './App';
import { initial, reducer } from './state';

const draft = (over: Partial<Draft> = {}): Draft => ({
  id: 1, job_id: 1, source_url: 'https://shop.example/items/wool-coat', title: 'Wool coat', category: 'outerwear',
  attributes: { color: 'camel' }, confidence: 0.75, model: 'keyword-v1', status: 'pending_review', version: 1,
  reviewed_by: null, low_confidence: false, ...over,
});

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

describe('api client', () => {
  it('rejects responses that do not match the contract', async () => {
    const client = createClient('', () => 'anna', async () => json(200, [{ ...draft(), confidence: 'high' }]));
    await expect(client.drafts()).rejects.toThrow();
  });

  it('turns a 409 into a ConflictError carrying the server copy', async () => {
    const current = draft({ version: 3, title: 'Camel coat' });
    const client = createClient('', () => 'anna', async () => json(409, { detail: { message: 'Changed by someone else.', current } }));
    const error = await client.approve(draft()).catch(e => e);
    expect(error).toBeInstanceOf(ConflictError);
    expect(error.current.title).toBe('Camel coat');
  });

  it('sends the version the reviewer saw and who they are', async () => {
    const calls: [string, RequestInit][] = [];
    const client = createClient('/api', () => 'anna', async (url, init) => {
      calls.push([String(url), init!]);
      return json(200, draft({ version: 2, status: 'approved' }));
    });
    await client.approve(draft());
    expect(calls[0]![0]).toBe('/api/drafts/1/approve');
    expect(JSON.parse(String(calls[0]![1].body))).toEqual({ version: 1 });
    expect((calls[0]![1].headers as Record<string, string>)['X-Reviewer']).toBe('anna');
  });
});

describe('queue reducer', () => {
  it('removes decided drafts and keeps edited ones in place', () => {
    let s = reducer(initial, { type: 'loaded', drafts: [draft(), draft({ id: 2 })] });
    s = reducer(s, { type: 'updated', draft: draft({ id: 1, status: 'approved', version: 2 }) });
    s = reducer(s, { type: 'updated', draft: draft({ id: 2, title: 'Edited', version: 2 }) });
    expect(s.drafts.map(d => [d.id, d.title])).toEqual([[2, 'Edited']]);
  });

  it('keeps bulk conflicts selected and explains why', () => {
    let s = reducer(initial, { type: 'loaded', drafts: [draft(), draft({ id: 2 })] });
    s = reducer(s, { type: 'toggleAll' });
    s = reducer(s, { type: 'bulkDone', approved: [1], conflicts: [2] });
    expect(s.drafts.map(d => d.id)).toEqual([2]);
    expect([...s.selected]).toEqual([2]);
    expect(s.notices[2]?.kind).toBe('conflict');
  });
});

describe('<App />', () => {
  beforeEach(() => localStorage.setItem('reviewed-imports:reviewer', 'anna'));

  it('shows the latest version when an approval conflicts', async () => {
    const current = draft({ version: 2, title: 'Camel wool coat' });
    const client = {
      ...createClient('', () => 'anna', async () => json(200, [])),
      drafts: async () => [draft()],
      jobs: async () => [],
      approve: async () => { throw new ConflictError('This draft was changed by someone else.', current); },
    };
    render(<App client={client} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Showing the latest version'));
    expect(screen.getByLabelText('Title')).toHaveValue('Camel wool coat');
  });
});
