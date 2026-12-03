import {tHtml, tText} from '../../core/i18n.js';
import {$} from '../../core/ui.js';
import {preferenceStatus} from '../../core/preferences.js';

export function mountNotesAssistant(panel, ctx) {
  const details = panel.closest('details');
  let loaded = false;
  async function load() {
    if (loaded || !details.open) return;
    loaded = true;
    try {
      const settings = await ctx.api('/admin/notes-assistant');
      if (!panel.isConnected) return;
      panel.innerHTML = `<form><p class="muted" data-ai-key-status></p>
        <fieldset class="notes-assistant-accounts">
          <legend>${tHtml('admin:notesAssistantAccount')}</legend>
          <div class="notes-assistant-actions">
            <button type="button" class="secondary" data-ai-select-all>${tHtml('admin:notesAssistantSelectAll')}</button>
            <button type="button" class="secondary" data-ai-clear>${tHtml('admin:notesAssistantClear')}</button>
          </div>
          <div data-ai-users></div>
        </fieldset>
        <button type="submit" class="primary">${tHtml('notes:save')}</button>
        <p role="alert" data-ai-error></p>
      </form>`;
      const form = $('form', panel);
      const field = $('fieldset', form);
      const users = $('[data-ai-users]', form);
      const selectAll = $('[data-ai-select-all]', form);
      const clear = $('[data-ai-clear]', form);
      function render(value) {
        const selected = new Set(value.user_ids);
        const options = value.users.map(user => {
          const label = document.createElement('label');
          label.className = 'check-label';
          const input = document.createElement('input');
          Object.assign(input, {type: 'checkbox', name: 'user_ids', value: user.id, checked: selected.has(user.id)});
          label.append(input, document.createTextNode(user.login));
          return label;
        });
        users.replaceChildren(...(options.length ? options : [tText('admin:noAccountsFound')]));
        selectAll.disabled = clear.disabled = !options.length;
        $('[data-ai-key-status]', form).textContent = tText(value.configured ? 'admin:notesAssistantKeySet' : 'admin:notesAssistantKeyMissing');
        preferenceStatus(panel, tText(value.enabled ? 'admin:notesAssistantOn' : 'admin:notesAssistantOff'));
      }
      const select = checked => {
        for (const input of users.querySelectorAll('input')) input.checked = checked;
      };
      selectAll.onclick = () => select(true);
      clear.onclick = () => select(false);
      render(settings);
      form.onsubmit = async event => {
        event.preventDefault();
        const button = $('button[type=submit]', form);
        const status = $('[data-ai-error]', form);
        if (button.disabled) return;
        const user_ids = new FormData(form).getAll('user_ids');
        button.disabled = field.disabled = true;
        status.textContent = '';
        try {
          const saved = await ctx.api('/admin/notes-assistant', 'PUT', {user_ids});
          ctx.state.me.notes_assistant_enabled = saved.account_enabled;
          render(saved);
          ctx.toast(tText('admin:notesAssistantSaved'));
        } catch (error) { status.textContent = error.message; }
        finally { button.disabled = field.disabled = false; }
      };
    } catch (error) { panel.textContent = error.message; loaded = false; }
  }
  details.addEventListener('toggle', load);
  load();
}
