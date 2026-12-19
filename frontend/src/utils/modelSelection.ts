/**
 * Model ID matching shared by Settings and the composer.
 *
 * config.yaml stores the resolved bare/slash form (``anthropic/claude-opus-4.6``)
 * while the catalog may expose the same model through a WebUI-only
 * ``@provider:`` prefix (``@nous:anthropic/claude-opus-4.6``). Compare the
 * trailing model name so a saved default still matches its catalog entry.
 *
 * Keep this in sync with `_normalize_model_id_for_match()` in
 * `backend/app/api/config.py`.
 */
export function normalizeModelId(modelId: string): string {
  let id = (modelId || '').trim().toLowerCase();
  if (id.startsWith('@')) {
    id = id.split(':').slice(1).join(':');
  }
  if (id.includes('/')) {
    id = id.split('/').slice(1).join('/');
  }
  return id.replace(/-/g, '.');
}

export function sameModelId(a: string | null | undefined, b: string | null | undefined): boolean {
  if (!a || !b) return false;
  return normalizeModelId(a) === normalizeModelId(b);
}

/** Whether any ID in *ids* matches *modelId* under the normalized comparison. */
export function catalogHasModel(ids: Iterable<string>, modelId: string | null | undefined): boolean {
  if (!modelId) return false;
  const target = normalizeModelId(modelId);
  for (const id of ids) {
    if (normalizeModelId(id) === target) return true;
  }
  return false;
}

/**
 * Strip the WebUI-only `@provider:` hint from a model id.
 *
 * The hint is an internal routing detail: it never appears in the catalog
 * ids of the active provider (those are listed bare) and it must not leak
 * into the UI text.
 */
export function stripProviderHint(modelId: string | null | undefined): string {
  const id = (modelId || '').trim();
  if (id.startsWith('@') && id.includes(':')) {
    return id.slice(id.indexOf(':') + 1);
  }
  return id;
}

/** The provider named by a model id's `@provider:` hint ('' when there is none). */
export function modelProviderHint(modelId: string | null | undefined): string {
  const id = (modelId || '').trim();
  if (id.startsWith('@') && id.includes(':')) {
    return id.slice(1, id.indexOf(':')).toLowerCase();
  }
  return '';
}

export interface CatalogGroup {
  provider_id?: string;
  models: { id: string }[];
}

/**
 * Find the catalog entry that denotes *modelId* and return its id.
 *
 * A stored session model and the catalog ids can differ in form: the catalog
 * lists the active provider's ids bare (`deepseek-flash`) while a stored
 * session model may carry the WebUI-only provider hint
 * (`@deepseek:deepseek-flash`).  The hint names the serving provider, so it
 * decides which group the model is looked up in — without it the picker
 * would show no selection at all.
 *
 * Returns null when the catalog does not offer the model.
 */
export function findCatalogModelId(
  groups: CatalogGroup[],
  modelId: string | null | undefined,
  activeProvider?: string | null,
): string | null {
  const target = (modelId || '').trim();
  if (!target) return null;
  const targetKey = stripProviderHint(target).toLowerCase();
  const matches = (id: string) => stripProviderHint(id).toLowerCase() === targetKey;

  // 1. Exact id — the stored value already is a catalog id.
  for (const g of groups) {
    for (const m of g.models) {
      if (m.id === target) return m.id;
    }
  }

  // 2. The hint names the provider — look there first.
  const hint = modelProviderHint(target);
  if (hint) {
    for (const g of groups) {
      if ((g.provider_id || '').toLowerCase() !== hint) continue;
      for (const m of g.models) {
        if (matches(m.id)) return m.id;
      }
    }
  }

  // A hinted id its provider no longer offers must not be remapped to
  // another provider's same-named model — that would mark a model the
  // conversation does not run as selected (issue #55).
  if (hint) return null;

  // 3. Bare id routes to the active provider; fall back to any group.
  const active = (activeProvider || '').toLowerCase();
  const ordered = active
    ? [...groups.filter((g) => (g.provider_id || '').toLowerCase() === active), ...groups]
    : groups;
  for (const g of ordered) {
    for (const m of g.models) {
      if (matches(m.id)) return m.id;
    }
  }
  return null;
}

/**
 * Reverse-map a stored cron job's model to the model picker's option id
 * (issue #159).
 *
 * Cron storage keeps the BARE model plus a separate provider — the
 * `@provider:` prefix is WebUI-only syntax (see `_split_cron_model_identity`
 * in `backend/app/api/routes.py`) — while the picker's option ids are
 * `@provider:model` composites. Reopening the edit form therefore has to
 * upgrade the stored value to the id the select actually renders, trying
 * in order:
 *
 *  1. the exact `@<provider>:<model>` composite;
 *  2. an option on the job's provider card whose split model part matches;
 *  3. any option whose split model part matches;
 *  4. the bare stored id (today's behavior — validation still passes).
 *
 * `currentModel` is the form's live value: when it differs from the stored
 * model the user has already re-picked, so it is returned untouched. When
 * it is omitted the mapping applies unconditionally (pure reverse-map).
 */
export function pickerValueForJob(
  job: { model?: string | null; provider?: string | null } | null | undefined,
  groups: CatalogGroup[],
  currentModel?: string | null,
): string {
  const stored = (job?.model || '').trim();
  if (!stored) return currentModel ?? '';
  // Untouched-state rule: a fresh user pick wins over the stored value.
  if (currentModel != null && currentModel !== stored) return currentModel;
  const provider = (job?.provider || '').trim();
  const options = groups.flatMap((g) =>
    g.models.map((m) => ({ id: m.id, card: g.provider_id || '' })),
  );

  // 1. Exact `@provider:model` composite.
  if (provider) {
    const exact = `@${provider}:${stored}`;
    if (options.some((o) => o.id === exact)) return exact;
  }
  // 2. The job's provider card owns an option with this model part.
  if (provider) {
    const card = provider.toLowerCase();
    const hit = options.find(
      (o) => o.card.toLowerCase() === card && stripProviderHint(o.id) === stored,
    );
    if (hit) return hit.id;
  }
  // 3. Any card offering the model.
  const any = options.find((o) => stripProviderHint(o.id) === stored);
  if (any) return any.id;
  // 4. Bare fallback — keep today's behavior.
  return stored;
}

/**
 * Display value for the cron detail panel's Model card (issue #159 Task 15).
 *
 * Storage keeps the BARE model plus a separate provider while edit mode
 * shows the `@provider:model` composite the picker's option ids carry, so
 * the detail card upgrades a provider-pinned job through the very mapping
 * edit mode uses (`pickerValueForJob`): exact composite first, the job's
 * provider card next, any card offering the model last.
 *
 * Two deliberate differences from the picker mapping:
 *
 *  - an UNPINNED job stays bare: it follows config at runtime, so
 *    attributing it to some card's provider would be a lie (this deviates
 *    from pickerValueForJob's rule-3 fallback, which serves form values);
 *  - an empty/unloaded catalog stays bare for now — the component
 *    re-renders (and upgrades) once the groups arrive.
 *
 * An empty `job.model` returns '' so the existing `selectedJob.model &&`
 * guard keeps the card hidden.
 */
export function displayModelForJob(
  job: { model?: string | null; provider?: string | null } | null | undefined,
  groups: CatalogGroup[],
): string {
  const stored = (job?.model || '').trim();
  if (!stored) return '';
  const provider = (job?.provider || '').trim();
  if (!provider) return stored;
  if (!groups.length) return stored;
  return pickerValueForJob(job, groups);
}
