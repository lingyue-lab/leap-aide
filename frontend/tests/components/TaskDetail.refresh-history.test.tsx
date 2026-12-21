/**
 * TaskDetail — manual refresh button on the Execution History section
 * (issue #159 Task 13: mirrors GateAuraPanel's refresh affordance).
 *
 * The section's data comes from loadOutputs(job_id) in useCronStore (also
 * polled every 30s — untouched here); the button must re-run that same
 * loader for the selected job on click.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import TaskDetail from '@/components/tasks/TaskDetail';
import { useCronStore } from '@/stores/useCronStore';
import type { CronJob } from '@/types';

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
  // Never-resolving response: the assertions only need the loader call
  // itself, and a pending promise keeps later store updates out of the way.
  fetchMock.mockReturnValue(new Promise(() => {}));
  vi.stubGlobal('fetch', fetchMock);
  seedJob();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('TaskDetail — Execution History refresh button', () => {
  it('shows the refresh button in the Execution History header', () => {
    render(<TaskDetail />);
    // The test i18n bundle has no tasks.* keys, so t() falls back to the
    // English default passed at the call site.
    expect(screen.getByTitle('Refresh')).toBeInTheDocument();
    expect(
      screen.getByText('Execution History'),
    ).toBeInTheDocument();
  });

  it('re-runs the history loader for the selected job when clicked', () => {
    render(<TaskDetail />);

    // The mount effect already loaded the history once; clicking refresh
    // must trigger exactly one additional loadOutputs fetch for the job.
    const callsAfterMount = fetchMock.mock.calls.length;
    expect(callsAfterMount).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByTitle('Refresh'));

    expect(fetchMock.mock.calls.length).toBe(callsAfterMount + 1);
    const lastUrl = String(
      fetchMock.mock.calls[fetchMock.mock.calls.length - 1][0],
    );
    expect(lastUrl).toContain('/api/crons/output?job_id=job-1');
  });

  it('surfaces an error banner when Run now fails', async () => {
    fetchMock.mockImplementation((url: unknown) => {
      if (String(url).includes('/api/crons/run')) {
        return Promise.resolve(
          new Response(JSON.stringify({ error: 'edge gateway unreachable' }), {
            status: 502,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return new Promise(() => {});
    });

    render(<TaskDetail />);
    fireEvent.click(screen.getByTitle('Run now'));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('edge gateway unreachable');
  });
});
