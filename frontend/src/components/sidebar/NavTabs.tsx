import { useTranslation } from 'react-i18next';
import { useSkillStore } from '@/stores/useSkillStore';
import { useCronStore } from '@/stores/useCronStore';
import { useMemoryStore } from '@/stores/useMemoryStore';
import { useWorkspaceStore } from '@/stores/useWorkspaceStore';
import { useTerminalStore } from '@/stores/useTerminalStore';
import { getBrowserDesktopStatus, useBrowserDesktopStore } from '@/stores/useBrowserDesktopStore';
import { useSettingsTabStore } from '@/stores/useSettingsTabStore';
import { useGateAuraStore } from '@/stores/useGateAuraStore';
import { useSessionStore } from '@/stores/useSessionStore';
import { markSessionSeen } from '@/utils/sessionSeen';
import { gateProviders } from '@/utils/providersGate';
import { isSessionUnread } from '@/utils/unread';
import { setChatPanelActive, isChatPanelActive, clearPanelTabStates } from '@/utils/panelTabs';
import type { NavPanel } from '@/types';
import { Icon } from '@/components/common/Icons';
import { useAuth } from '@/contexts/AuthContext';

interface NavTabsProps {
  activePanel: NavPanel;
  onPanelChange: (panel: NavPanel) => void;
}

interface TabConfig {
  panel: NavPanel;
  labelKey: string;
  titleKey: string;
  icon: string;
}

export default function NavTabs({ activePanel, onPanelChange }: NavTabsProps) {
  const { t } = useTranslation('common');
  const { logout, authEnabled } = useAuth();
  const clearSelection = useSkillStore((s) => s.clearSelection);
  const setSkillsTabActive = useSkillStore((s) => s.setSkillsTabActive);
  const cancelEditing = useSkillStore((s) => s.cancelEditing);
  const setTasksTabActive = useCronStore((s) => s.setTasksTabActive);
  const setMemoryTabActive = useMemoryStore((s) => s.setMemoryTabActive);
  const setWorkspacesTabActive = useWorkspaceStore((s) => s.setWorkspacesTabActive);
  const setTerminalTabActive = useTerminalStore((s) => s.setTerminalTabActive);
  const setBrowserDesktopActive = useBrowserDesktopStore((s) => s.setBrowserDesktopActive);
  const desktopInfo = useBrowserDesktopStore((s) => s.info);
  const setSettingsTabActive = useSettingsTabStore((s) => s.setSettingsTabActive);
  const setGateAuraTabActive = useGateAuraStore((s) => s.setGateAuraTabActive);

  // M3 badge on the Desktop destination: surface degraded/stopped desktops
  // even while another panel is open (BrowserDesktopView polls the store).
  const desktopStatus = getBrowserDesktopStatus(desktopInfo);
  const desktopAlert = desktopStatus === 'degraded' || desktopStatus === 'stopped';

  // Derive whether any session has unread messages (for chat tab badge).
  // Uses the shared predicate so the panel dot can never disagree with the
  // session item badge or the workspace group dot. The panel dot is based on
  // the FULL store list — NavTabs does not own SessionList's source filter.
  const currentSessionId = useSessionStore((s) => s.currentSessionId);
  const hasSessionUnread = useSessionStore((s) =>
    s.sessions.some((ses) =>
      isSessionUnread(ses, {
        currentSessionId,
        chatPanelActive: isChatPanelActive(),
      })
    )
  );

  const tabs: TabConfig[] = [
    {
      panel: 'chat',
      labelKey: 'tabs.chat',
      titleKey: 'tabs.chat_title',
      icon: 'support_agent',
    },
    {
      panel: 'tasks',
      labelKey: 'tabs.tasks',
      titleKey: 'tabs.tasks_title',
      icon: 'calendar_month',
    },
    {
      panel: 'skills',
      labelKey: 'tabs.skills',
      titleKey: 'tabs.skills_title',
      icon: 'layers',
    },
    {
      panel: 'gateaura',
      labelKey: 'tabs.gateaura',
      titleKey: 'tabs.gateaura_title',
      icon: 'hub',
    },
    {
      panel: 'memory',
      labelKey: 'tabs.memory',
      titleKey: 'tabs.memory_title',
      icon: 'psychology',
    },
    {
      panel: 'workspaces',
      labelKey: 'tabs.workspaces',
      titleKey: 'tabs.workspaces_title',
      icon: 'folder_open',
    },
    {
      panel: 'terminal',
      labelKey: 'tabs.terminal',
      titleKey: 'tabs.terminal_title',
      icon: 'terminal_2',
    },
    {
      panel: 'browser-desktop',
      labelKey: 'tabs.browser_desktop',
      titleKey: 'tabs.browser_desktop_title',
      icon: 'desktop_windows',
    },
  ];

  // Shared with openProvidersSettings() (gate → Settings), which has to clear
  // the same flags for the main area to switch, not just the sidebar.
  const clearAllTabStates = clearPanelTabStates;

  const switchPanel = (panel: NavPanel) => {
    // Issue #16 UI invariant: switching panels NEVER awaits the network.
    // The previous implementation awaited gateProviders() (a fetch, possibly
    // a cold /api/providers) before calling onPanelChange — during a slow
    // catalog build that froze navigation for seconds.  Switch first,
    // then run the gate in the background; when providers are missing the
    // guide dialog still appears, but it only gates SENDING, not switching.
    cancelEditing();
    onPanelChange(panel);
    clearAllTabStates();
    // Track whether the chat panel is active so useStreamNotify can
    // correctly decide whether to mark a session as "seen" when its
    // background stream finishes.
    setChatPanelActive(panel === 'chat');
    if (panel === 'skills') {
      setSkillsTabActive(true);
    } else if (panel === 'tasks') {
      setTasksTabActive(true);
    } else if (panel === 'gateaura') {
      setGateAuraTabActive(true);
    } else if (panel === 'memory') {
      setMemoryTabActive(true);
    } else if (panel === 'workspaces') {
      setWorkspacesTabActive(true);
    } else if (panel === 'terminal') {
      setTerminalTabActive(true);
    } else if (panel === 'browser-desktop') {
      setBrowserDesktopActive(true);
    } else if (panel === 'settings') {
      setSettingsTabActive(true);
    } else if (panel === 'chat') {
      clearSelection();
      // Mark the current session as seen if it has unread messages
      // (normally handled by SessionItem.handleClick, but when switching
      // back to chat tab the session is already selected — no click needed)
      const currentSessionId = useSessionStore.getState().currentSessionId;
      if (currentSessionId) {
        markSessionSeen(currentSessionId);
      }
    }

    // Chat and Tasks need at least one configured model provider. The gate
    // runs AFTER the switch, in the background — if providers are missing
    // the guide dialog still pops (with a "Configure providers" CTA that
    // navigates to Settings), but it never blocks the panel switch itself.
    if (panel === 'chat' || panel === 'tasks') {
      void gateProviders().catch(() => {
        // Dialog or check threw — fail open; the panel is already switched
        // and sending is separately guarded by the composer.
      });
    }
  };

  return (
    <div className="nav-tabs">
      {/* Main tabs */}
      <div className="nav-tabs-main">
        {tabs.map((tab) => {
          const showDesktopAlert = tab.panel === 'browser-desktop' && desktopAlert;
          const title = showDesktopAlert
            ? `${t(tab.titleKey)} · ${t(`browser_desktop.status_${desktopStatus}`)}`
            : t(tab.titleKey);
          return (
            <button
              key={tab.panel}
              className={`nav-tab ${activePanel === tab.panel ? 'active' : ''}`}
              data-panel={tab.panel}
              data-label={t(tab.labelKey)}
              onClick={() => switchPanel(tab.panel)}
              title={title}
              aria-label={title}
            >
              <Icon name={tab.icon} size={24} fill={activePanel === tab.panel ? 1 : 0} />
              {tab.panel === 'chat' && hasSessionUnread && (
                <span className="nav-tab-dot" />
              )}
              {showDesktopAlert && (
                <span className={`nav-tab-dot nav-tab-dot-${desktopStatus}`} />
              )}
            </button>
          );
        })}
      </div>

      {/* Settings tab pinned at bottom */}
      <div className="nav-tabs-bottom">
        <button
          className={`nav-tab ${activePanel === 'settings' ? 'active' : ''}`}
          data-panel="settings"
          data-label={t('settings.preferences')}
          onClick={() => { void switchPanel('settings'); }}
          title={t('settings.preferences')}
          aria-label={t('settings.preferences')}
        >
          <Icon name="settings" size={24} fill={activePanel === 'settings' ? 1 : 0} />
        </button>
        {authEnabled && (
          <button
            className="nav-tab"
            onClick={() => { void logout(); }}
            data-label={t('logout')}
            title={t('logout')}
            aria-label={t('logout')}
          >
            <Icon name="logout" size={24} />
          </button>
        )}
      </div>
    </div>
  );
}
