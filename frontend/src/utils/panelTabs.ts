import { useBrowserDesktopStore } from '@/stores/useBrowserDesktopStore';
import { useCronStore } from '@/stores/useCronStore';
import { useGateAuraStore } from '@/stores/useGateAuraStore';
import { useMemoryStore } from '@/stores/useMemoryStore';
import { useSettingsTabStore } from '@/stores/useSettingsTabStore';
import { useSidebarPanelStore } from '@/stores/useSidebarPanelStore';
import { useSkillStore } from '@/stores/useSkillStore';
import { useTerminalStore } from '@/stores/useTerminalStore';
import { useWorkspaceStore } from '@/stores/useWorkspaceStore';

/**
 * Reset every non-chat panel flag.
 *
 * `MainContent`'s `NonTerminalContent` renders whichever non-chat view has its
 * flag set, and it checks workspaces / skills / memory / tasks BEFORE settings
 * — `workspacesTabActive && currentWorkspace` wins over `settingsTabActive`.
 * Any code that navigates to Settings from outside `NavTabs.switchPanel()`
 * must therefore clear the other flags first, otherwise the sidebar shows
 * Settings while the main area keeps rendering the previous panel
 * (issue #5, found in manual testing: Workspaces → Chat → "Configure
 * providers" left the workspace detail on screen).
 */
export function clearPanelTabStates(): void {
  useSkillStore.getState().setSkillsTabActive(false);
  useCronStore.getState().setTasksTabActive(false);
  useGateAuraStore.getState().setGateAuraTabActive(false);
  useMemoryStore.getState().setMemoryTabActive(false);
  useWorkspaceStore.getState().setWorkspacesTabActive(false);
  useTerminalStore.getState().setTerminalTabActive(false);
  useBrowserDesktopStore.getState().setBrowserDesktopActive(false);
  useSettingsTabStore.getState().setSettingsTabActive(false);
}

/**
 * Whether the chat panel is currently the active panel.
 *
 * Lives here (not in hooks/useStreamNotify) so that stores/notifyManager
 * can read it without importing the hook — useStreamNotify already
 * imports notifyManager, so the reverse import would be a cycle.
 */
let _chatPanelActive = useSidebarPanelStore.getState().activePanel === 'chat';

/** Record whether the chat panel is the active panel. */
export function setChatPanelActive(active: boolean): void {
  _chatPanelActive = active;
}

/** Read whether the chat panel is the active panel. */
export function isChatPanelActive(): boolean {
  return _chatPanelActive;
}

// Keep the flag in sync with the sidebar panel store. The panel can also be
// switched programmatically (utils/providersGate.ts → openProvidersSettings()
// jumps to Settings without going through NavTabs.switchPanel()), and the
// flag must never claim "chat is active" while the main area shows another
// panel — otherwise the session the user stopped reading would keep hiding
// its unread badge.
useSidebarPanelStore.subscribe((state) => {
  _chatPanelActive = state.activePanel === 'chat';
});
