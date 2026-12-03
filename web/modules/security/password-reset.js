import {tHtml} from '../../core/i18n.js';
import {$,esc} from '../../core/ui.js';
import {bindNewPasswordForm,newPasswordFields} from './password-feedback.js';

export async function mountPasswordReset(root, token, {api, brand, complete}) {
  const render = content => {
    root.innerHTML = `<main class="enroll"><a class="brand" href="/">${brand}</a><section class="auth-card">${content}</section></main>`;
  };
  const unavailable = () => render(`<h2>${tHtml('app:resetLinkUnavailable')}</h2>
    <p role="status">${tHtml('app:resetLinkRequestNew')}</p>
    <a class="text-link" href="/">${tHtml('app:signIn')}</a>`);
  if (!token || token.length < 40 || token.length > 100) {
    unavailable();
    return;
  }
  render(`<h2>${tHtml('app:newPassword')}</h2><p role="status">${tHtml('app:checkingPasswordResetLink')}</p>`);
  try {
    const status = await api('/password-reset/status', 'POST', {token}, false, {}, {timeoutMs: 15000});
    if (!status.available) {
      unavailable();
      return;
    }
  } catch (error) {
    render(`<h2>${tHtml('app:newPassword')}</h2><p class="error" role="alert">${esc(error.message)}</p>
      <button class="primary" data-reset-retry>${tHtml('app:retry')}</button>`);
    $('[data-reset-retry]', root).onclick = () => mountPasswordReset(root, token, {api, brand, complete});
    return;
  }
  render(`<h2>${tHtml('app:newPassword')}</h2>
    <p>${tHtml('app:resetPasswordInstructions')}</p>
    <p class="hint" id="new-password-requirements">${tHtml('app:newPasswordRequirements')}</p>
    <form data-reset-password novalidate>
      ${newPasswordFields({name: 'password', newLabel: 'app:newPassword', repeatLabel: 'app:repeatPassword'})}
      <details>
        <summary>${tHtml('app:hintOptional')}</summary>
        <label>${tHtml('app:passwordHintOptional')}<input name="password_hint" maxlength="200" autocomplete="off" placeholder="${tHtml('app:doNotEnterThePasswordItself')}"></label>
      </details>
      <button class="primary" type="submit">${tHtml('app:saveNewPassword')}</button>
    </form>`);
  bindNewPasswordForm($('[data-reset-password]', root), 'password', async (fields, password) => {
    try {
      await api('/password-reset', 'POST', {token, password, password_hint: fields.get('password_hint')});
    } catch (error) {
      if (error.data?.code === 'linkUsedOrExpired') {
        unavailable();
        return;
      }
      throw error;
    }
    await complete();
  });
}
