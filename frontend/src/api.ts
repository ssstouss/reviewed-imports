// Typed client for the review API. Every response is parsed with Zod: if the backend
// drifts from what the UI expects, the UI fails loudly at the boundary instead of
// rendering half-valid data.
import { z } from 'zod';

export const CATEGORIES = ['outerwear', 'knitwear', 'shirts', 'trousers', 'dresses', 'shoes', 'accessories', 'other'] as const;

export const Draft = z.object({
  id: z.number().int(),
  job_id: z.number().int(),
  source_url: z.string(),
  title: z.string(),
  category: z.enum(CATEGORIES),
  attributes: z.record(z.string()),
  confidence: z.number().min(0).max(1),
  model: z.string(),
  status: z.enum(['pending_review', 'approved', 'rejected']),
  version: z.number().int().positive(),
  reviewed_by: z.string().nullable(),
  low_confidence: z.boolean(),
});
export type Draft = z.infer<typeof Draft>;

export const Job = z.object({
  id: z.number().int(),
  source_url: z.string(),
  status: z.enum(['pending', 'dispatched', 'running', 'succeeded', 'failed']),
  attempts: z.number().int(),
  last_error: z.string().nullable(),
  created_at: z.string(),
});
export type Job = z.infer<typeof Job>;

const ImportResponse = z.object({ jobs: z.array(Job), created: z.number().int() });
const BulkResult = z.object({ approved: z.array(z.number()), conflicts: z.array(z.number()) });
const ConflictBody = z.object({ detail: z.object({ message: z.string(), current: Draft }) });

/** Someone else changed the draft first. Carries the server's current copy. */
export class ConflictError extends Error {
  constructor(message: string, readonly current: Draft) {
    super(message);
  }
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export type Edit = Partial<Pick<Draft, 'title' | 'category' | 'attributes'>>;

export function createClient(base = '/api', reviewer: () => string = () => '', fetchImpl: typeof fetch = fetch) {
  async function call<T>(schema: z.ZodType<T>, path: string, init?: RequestInit): Promise<T> {
    const response = await fetchImpl(base + path, {
      ...init,
      headers: { 'Content-Type': 'application/json', 'X-Reviewer': reviewer(), ...init?.headers },
    });
    const body: unknown = await response.json().catch(() => null);
    if (response.status === 409) {
      const parsed = ConflictBody.parse(body);
      throw new ConflictError(parsed.detail.message, parsed.detail.current);
    }
    if (!response.ok) {
      const detail = (body as { detail?: unknown } | null)?.detail;
      throw new ApiError(typeof detail === 'string' ? detail : `Request failed (${response.status})`, response.status);
    }
    return schema.parse(body);
  }
  const post = (body: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(body) });

  return {
    drafts: () => call(z.array(Draft), '/drafts'),
    jobs: () => call(z.array(Job), '/imports?limit=20'),
    submit: (urls: string[]) => call(ImportResponse, '/imports', post({ urls })),
    edit: (d: Draft, edit: Edit) =>
      call(Draft, `/drafts/${d.id}`, { method: 'PATCH', body: JSON.stringify({ version: d.version, ...edit }) }),
    approve: (d: Draft) => call(Draft, `/drafts/${d.id}/approve`, post({ version: d.version })),
    reject: (d: Draft) => call(Draft, `/drafts/${d.id}/reject`, post({ version: d.version })),
    bulkApprove: (ds: Draft[]) =>
      call(BulkResult, '/drafts/bulk-approve', post({ items: ds.map(d => ({ id: d.id, version: d.version })) })),
  };
}
export type Client = ReturnType<typeof createClient>;
