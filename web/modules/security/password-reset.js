import {tHtml,tText} from '../../core/i18n.js';
import {$,esc,formBind} from '../../core/ui.js';
import {requireStrongPassword} from '../../core/passwords.js';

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
    <p class="hint" id="reset-password-requirements">${tHtml('app:resetPasswordRequirements')}</p>
    <form data-reset-password novalidate>
      <label>${tHtml('app:newPassword')}<input name="password" type="password" minlength="12" maxlength="256" required autocomplete="new-password" aria-describedby="reset-password-requirements reset-password-error"></label>
      <label>${tHtml('app:repeatPassword')}<input name="repeat" type="password" minlength="12" maxlength="256" required autocomplete="new-password" aria-describedby="reset-password-error"></label>
      <details>
        <summary>${tHtml('app:hintOptional')}</summary>
        <label>${tHtml('app:passwordHintOptional')}<input name="password_hint" maxlength="200" autocomplete="off" placeholder="${tHtml('app:doNotEnterThePasswordItself')}"></label>
      </details>
      <p class="error" role="alert" id="reset-password-error" hidden></p>
      <button class="primary" type="submit">${tHtml('app:saveNewPassword')}</button>
    </form>`);
  const form = $('[data-reset-password]', root);
  const message = $('#reset-password-error', form);
  formBind(form, async fields => {
    message.hidden = true;
    const password = fields.get('password');
    let field = form.elements.password;
    try {
      requireStrongPassword(password);
      if (password !== fields.get('repeat')) {
        field = form.elements.repeat;
        throw new Error(tText('app:passwordsDoNotMatch'));
      }
      await api('/password-reset', 'POST', {token, password, password_hint: fields.get('password_hint')});
    } catch (error) {
      if (error.data?.code === 'linkUsedOrExpired') {
        unavailable();
        return;
      }
      message.textContent = error.message;
      message.hidden = false;
      field.focus();
      return;
    }
    await complete();
  });
}
