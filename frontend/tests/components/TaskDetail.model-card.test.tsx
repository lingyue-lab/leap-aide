/**
 * TaskDetail — the Model card shows the provider-qualified id for
 * provider-pinned jobs (issue #159 Task 15).
 *
 * Cron storage keeps the BARE model plus a separate provider (the
 * `@provider:` prefix is WebUI-only syntax), while edit mode shows the
 * `@provider:model` composite the picker's option ids carry. The detail
 * card mirrors edit mode for pinned jobs; unpinned jobs follow config at
 * runtime and must stay bare rather than inherit a card's provider. The
 * mount effect fires the same store-deduped catalog load TaskForm uses.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import TaskDetail from '@/components/tasks/TaskDetail';
import { useCronStore } from '@/stores/useCronStore';
import { useModelsStore } from '@/stores/useModelsStore';
import type { CronJob, ModelsResponse } from '@/types';

const groups: ModelsResponse['groups'] = [
  {
    provider: 'Xiaomi Token Plan',
    provider_id: 'xiaomi-token-plan',
    models: [
      { id: '@xiaomi-token-plan:mimo-v2.6-flash', label: 'MiMo v2.6 Flash' },
      { id: '@xiaomi-token-plan:mimo-v2.6-pro', label: 'MiMo v2.6 Pro' },
    ],
  },
];

const fetchMock = vi.fn();

function seedJob(job: Partial<CronJob> = {}) {
  useCronStore.setState({
    jobs: [],
    selectedJob: {
      id: 'job-1',
      name: 'Nightly report',
      schedule: 'every day at 03:00',
      prompt: 'Generate the nightly report',
      deliver: 'local',
      enabled: true,
      ...job,
    },
    outputs: [],
    loadingOutputs: false,
    showNewJobForm: false,
    showEditJobForm: false,
  });
}

beforeEach(() => {
  fetchMock.mockReset();
  // Never-resolving response: the mount effects only need the loader calls
  // themselves, and a pending promise keeps later store updates quiet.
  fetchMock.mockReturnValue(new Promise(() => {}));
  vi.stubGlobal('fetch', fetchMock);
  seedJob({ model: 'mimo-v2.6-flash', provider: 'xiaomi-token-plan' });
  // Fresh, complete catalog: the mount load() short-circuits on the TTL,
  // so these assertions read the seeded groups instead of the network.
  useModelsStore.setState({
    data: { groups },
    status: 'ready',
    error: null,
    fetchedAt: Date.now(),
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  useModelsStore.setState({ data: null, status: 'idle', error: null, fetchedAt: null });
});

describe('TaskDetail — Model card (issue #159 Task 15)', () => {
  it('renders the @provider:model composite for a provider-pinned job', () => {
    render(<TaskDetail />);
    // The test i18n bundle has no tasks.* keys, so t() falls back to the
    // English default passed at the call site.
    expect(screen.getByText('Model')).toBeInTheDocument();
    expect(
      screen.getByText('@xiaomi-token-plan:mimo-v2.6-flash'),
    ).toBeInTheDocument();
  });

  it('keeps an unpinned job bare even though a card offers the composite', () => {
    seedJob({ model: 'mimo-v2.6-flash', provider: null });
    render(<TaskDetail />);
    expect(screen.getByText('mimo-v2.6-flash')).toBeInTheDocument();
  });

  it('requests the shared model catalog on mount when none is loaded', () => {
    useModelsStore.setState({ data: null, status: 'idle', error: null, fetchedAt: null });
    render(<TaskDetail />);
    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls.some((u) => u.includes('/api/models'))).toBe(true);
  });
});
