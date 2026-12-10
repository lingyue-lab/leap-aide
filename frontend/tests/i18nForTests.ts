/**
 * Lightweight i18next bootstrap for vitest.
 *
 * jsdom + react-i18next: without `i18n.init()`, `useTranslation()` returns
 * the raw key (e.g. `workspace.title`). That makes screen.getByText fragile
 * to translation drift, so we initialise a small English resource bundle
 * that covers every namespace referenced by components in this directory.
 *
 * If a component under test introduces a new key, add it here — keep this
 * file minimal so test setup stays fast.
 */
import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';

void i18n
  .use(initReactI18next)
  .init({
    lng: 'en',
    fallbackLng: 'en',
    defaultNS: 'common',
    ns: ['common', 'chat'],
    interpolation: { escapeValue: false },
    resources: {
      en: {
        workspace: {
          title: 'Workspace',
          hide_panel: 'Hide panel',
          parent_dir: 'Parent directory',
          new_file: 'New file',
          new_folder: 'New folder',
          refresh: 'Refresh',
          close_preview: 'Close preview',
          close: 'Close',
        },
        chat: {
          composer: {
            model_unavailable: 'unavailable',
            default_model_key_missing:
              "Default model unavailable: its provider's API key is missing or was removed. Re-add it in Settings.",
            placeholder: 'Message LeapAide...',
            send: 'Send',
          },
          mode: { manual: 'Manual', smart: 'Smart', yolo: 'YOLO' },
          reasoning: {
            label: 'Reasoning Effort',
            default: 'Default',
            none: 'None',
            minimal: 'Minimal',
            low: 'Low',
            medium: 'Medium',
            high: 'High',
            xhigh: 'XHigh',
          },
          liveTokens: {
            tooltip: 'Approximate tokens generated so far in this turn, counted in your browser from the text as it arrives — not the provider\'s exact count',
          },
        },
        common: {
          // Components under test call t('common.save') etc.; the real
          // en/common.json nests these under a top-level `common` object.
          common: {
            save: 'Save',
            saving: 'Saving...',
            saved: 'Saved',
            cancel: 'Cancel',
          },
          no_matching_commands: 'No matching commands',
          ok: 'OK',
          settings: {
            fields: {
              default_model: 'Default Model',
              default_model_hint: 'Model used for new conversations',
              default_model_unavailable: 'This model is no longer offered by the configured provider.',
              default_model_key_missing:
                "The API key for this model's provider is missing or was removed. Re-add it in Model Providers.",
              default_model_current: 'Current',
              default_reasoning_effort: 'Default Reasoning Effort',
              default_reasoning_effort_hint: 'Global default reasoning effort',
              default_mode: 'Default Approval Mode',
              default_mode_hint: 'Approval mode for new sessions',
              approval_timeout: 'Approval Timeout',
              approval_timeout_hint: 'Auto-deny after N seconds',
              clarify_timeout: 'Clarify Timeout',
              clarify_timeout_hint: 'Wait N seconds; on timeout the model continues on its own',
            },
          },
          add: 'Add',
          cancel: 'Cancel',
          adding: 'Adding…',
          workspaces: {
            new_workspace: 'New Workspace',
            form: {
              path_label: 'Workspace Path',
              path_hint: '(absolute path to a directory)',
              path_helper:
                'Start typing to see directory suggestions below. Click a suggestion (or use ↑↓ and Tab/Enter) to complete the path.',
              path_placeholder: '/home/user/my-project',
              name_label: 'Display Name',
              name_hint: '(optional — defaults to folder name)',
              name_placeholder: 'e.g. My Project',
              suggestions_title: 'Directory suggestions',
              error_path_required: 'Path is required',
              error_add_failed: 'Failed to add workspace',
            },
          },
          sessions: {
            subagent: 'Subagent',
            actions: 'Actions',
            confirm_delete: 'Delete this session?',
            compress_confirm: 'Compress this session?',
            clear_streaming_warn: 'Cannot clear a streaming session.',
            stop_all: 'Stop everything now',
            stop_all_tooltip: 'Stop this turn and every running subagent',
            stop_all_empty: 'No running turn or subagent to stop',
            stop_turn_tooltip: 'Stop this turn (subagents keep running)',
          },
          providers: {
            gate: {
              title: 'Add an API key to get started',
              description: 'No model providers are configured yet.',
              configure: 'Configure providers',
            },
          },
        },
      },
    },
  });

export default i18n;
