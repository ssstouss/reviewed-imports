// Review queue state as a reducer, so every transition is explicit and testable
// without rendering anything.
import type { Draft } from './api';

export type Notice = { kind: 'conflict' | 'error'; text: string };

export type State = {
  drafts: Draft[];
  selected: Set<number>;
  notices: Record<number, Notice>;
  busy: Set<number>;
};

export type Action =
  | { type: 'loaded'; drafts: Draft[] }
  | { type: 'toggle'; id: number }
  | { type: 'toggleAll' }
  | { type: 'busy'; id: number }
  | { type: 'updated'; draft: Draft }
  | { type: 'conflict'; current: Draft; text: string }
  | { type: 'failed'; id: number; text: string }
  | { type: 'bulkDone'; approved: number[]; conflicts: number[] };

export const initial: State = { drafts: [], selected: new Set(), notices: {}, busy: new Set() };

const without = <T,>(set: Set<T>, value: T) => { const next = new Set(set); next.delete(value); return next; };
const dropNotice = (notices: Record<number, Notice>, id: number) => {
  const { [id]: _removed, ...rest } = notices;
  return rest;
};

export function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'loaded': {
      const ids = new Set(action.drafts.map(d => d.id));
      return {
        ...state,
        drafts: action.drafts,
        selected: new Set([...state.selected].filter(id => ids.has(id))),
      };
    }
    case 'toggle':
      return { ...state, selected: state.selected.has(action.id) ? without(state.selected, action.id) : new Set(state.selected).add(action.id) };
    case 'toggleAll':
      return { ...state, selected: state.selected.size === state.drafts.length ? new Set() : new Set(state.drafts.map(d => d.id)) };
    case 'busy':
      return { ...state, busy: new Set(state.busy).add(action.id) };
    case 'updated': {
      // A decided draft leaves the queue; an edited one is replaced in place.
      const decided = action.draft.status !== 'pending_review';
      return {
        ...state,
        drafts: decided ? state.drafts.filter(d => d.id !== action.draft.id) : state.drafts.map(d => (d.id === action.draft.id ? action.draft : d)),
        selected: without(state.selected, action.draft.id),
        busy: without(state.busy, action.draft.id),
        notices: dropNotice(state.notices, action.draft.id),
      };
    }
    case 'conflict': {
      // Show the server's copy; the reviewer decides again with current information.
      const { current } = action;
      const stillPending = current.status === 'pending_review';
      return {
        ...state,
        drafts: stillPending ? state.drafts.map(d => (d.id === current.id ? current : d)) : state.drafts,
        busy: without(state.busy, current.id),
        selected: without(state.selected, current.id),
        notices: { ...state.notices, [current.id]: { kind: 'conflict', text: stillPending ? `${action.text} Showing the latest version.` : `${action.text}` } },
      };
    }
    case 'failed':
      return { ...state, busy: without(state.busy, action.id), notices: { ...state.notices, [action.id]: { kind: 'error', text: action.text } } };
    case 'bulkDone':
      return {
        ...state,
        drafts: state.drafts.filter(d => !action.approved.includes(d.id)),
        selected: new Set(action.conflicts),
        notices: Object.fromEntries([
          ...Object.entries(state.notices).filter(([id]) => !action.approved.includes(Number(id))),
          ...action.conflicts.map(id => [id, { kind: 'conflict', text: 'Changed since you loaded it; not approved. Review again.' } satisfies Notice]),
        ]),
      };
  }
}
