import { describe, it, expect } from 'vitest';
import { effectiveLastSeen, unreadCount, isSessionUnread } from '@/utils/unread';
import type { SessionListItem } from '@/types';

const session = (overrides: Partial<SessionListItem> = {}): SessionListItem =>
  ({
    session_id: 's1',
    title: 's1',
    created_at: 0,
    message_count: 0,
    ...overrides,
  }) as SessionListItem;

describe('unread — effectiveLastSeen', () => {
  it('treats a null last_seen_msg_count as 0 (all messages unread)', () => {
    expect(effectiveLastSeen(session({ last_seen_msg_count: null }))).toBe(0);
  });

  it('treats a missing last_seen_msg_count as 0', () => {
    expect(effectiveLastSeen(session())).toBe(0);
  });

  it('returns the stored last_seen_msg_count when present', () => {
    expect(effectiveLastSeen(session({ last_seen_msg_count: 7 }))).toBe(7);
  });
});

describe('unread — unreadCount', () => {
  it('counts every message as unread when last_seen_msg_count is null', () => {
    expect(unreadCount(session({ message_count: 12, last_seen_msg_count: null }))).toBe(12);
  });

  it('counts every message as unread when last_seen_msg_count is missing', () => {
    expect(unreadCount(session({ message_count: 12 }))).toBe(12);
  });

  it('returns the difference when last_seen_msg_count is below message_count', () => {
    expect(unreadCount(session({ message_count: 14, last_seen_msg_count: 10 }))).toBe(4);
  });

  it('returns 0 (never negative) when last_seen_msg_count is at or above message_count', () => {
    expect(unreadCount(session({ message_count: 10, last_seen_msg_count: 10 }))).toBe(0);
    expect(unreadCount(session({ message_count: 10, last_seen_msg_count: 99 }))).toBe(0);
  });
});

describe('unread — isSessionUnread', () => {
  it('is false when there is no unread message', () => {
    expect(
      isSessionUnread(session({ message_count: 10, last_seen_msg_count: 10 }), {
        currentSessionId: null,
        chatPanelActive: true,
      })
    ).toBe(false);
  });

  it('is true for a background session with unread messages', () => {
    expect(
      isSessionUnread(session({ session_id: 's2', message_count: 14, last_seen_msg_count: 10 }), {
        currentSessionId: 's1',
        chatPanelActive: true,
      })
    ).toBe(true);
  });

  it('excludes the session the user is currently reading', () => {
    expect(
      isSessionUnread(session({ session_id: 's1', message_count: 14, last_seen_msg_count: 10 }), {
        currentSessionId: 's1',
        chatPanelActive: true,
      })
    ).toBe(false);
  });

  it('does NOT exclude the current session when the chat panel is not active', () => {
    expect(
      isSessionUnread(session({ session_id: 's1', message_count: 14, last_seen_msg_count: 10 }), {
        currentSessionId: 's1',
        chatPanelActive: false,
      })
    ).toBe(true);
  });

  it('excludes a session that is currently streaming', () => {
    expect(
      isSessionUnread(
        session({ session_id: 's2', message_count: 14, last_seen_msg_count: 10, active_stream_id: 'st-1' }),
        { currentSessionId: null, chatPanelActive: true }
      )
    ).toBe(false);
  });
});
