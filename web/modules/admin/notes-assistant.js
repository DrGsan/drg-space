import {tHtml, tText} from '../../core/i18n.js';
import {$} from '../../core/ui.js';

export function notesAssistantControl() {
  return `<div class="admin-account-assistant" data-account-assistant>
    <button class="admin-assistant-switch" type="button" role="switch" aria-checked="false"
      aria-label="${tHtml('admin:notesAssistant')}" disabled>
      <span class="admin-assistant-copy">
        <strong>${tHtml('admin:notesAssistant')}</strong>
        <span data-assistant-status aria-live="polite">${tHtml('admin:notesAssistantLoading')}</span>
      </span>
      <span class="admin-assistant-track" aria-hidden="true"></span>
    </button>
    <p class="hint" data-assistant-key hidden></p>
    <p class="error" data-assistant-error role="alert" hidden></p>
  </div>`;
}

export async function mountNotesAssistant(dialog, ctx, user) {
  const control = $('[data-account-assistant]', dialog);
  if (!control) return;
  const button = $('button', control);
  const status = $('[data-assistant-status]', control);
  const key = $('[data-assistant-key]', control);
  const error = $('[data-assistant-error]', control);
  const path = '/admin/users/' + encodeURIComponent(user.id) + '/notes-assistant';
  let settings;

  function render(value) {
    settings = value;
    status.textContent = tText(value.enabled ? 'admin:notesAssistantOn' : 'admin:notesAssistantOff');
    button.setAttribute('aria-checked', String(value.enabled));
    button.disabled = !value.configured && !value.enabled;
    key.textContent = value.configured ? '' : tText('admin:notesAssistantKeyMissing');
    key.hidden = value.configured;
    if (user.current && ctx.state.me?.id === user.id) ctx.state.me.notes_assistant_enabled = value.configured && value.enabled;
  }

  function fail(reason) {
    error.textContent = reason.message;
    error.hidden = false;
  }

  try {
    const value = await ctx.api(path);
    if (!control.isConnected) return;
    render(value);
  } catch (reason) {
    status.hidden = true;
    fail(reason);
    return;
  }

  button.onclick = async () => {
    if (button.disabled) return;
    button.disabled = true;
    error.hidden = true;
    try {
      render(await ctx.api(path, 'PUT', {enabled: !settings.enabled}));
      if (control.isConnected) ctx.toast(tText(settings.enabled ? 'admin:notesAssistantGranted' : 'admin:notesAssistantRevoked'));
    } catch (reason) {
      render(settings);
      fail(reason);
    }
  };
}
