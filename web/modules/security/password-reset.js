import {tHtml,tText} from '../../core/i18n.js';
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
      <div data-reset-code hidden><label>${tHtml('security:label2faOrRecoveryCode')}<input name="code" autocomplete="one-time-code" maxlength="100"></label></div>
      <button class="primary" type="submit">${tHtml('app:saveNewPassword')}</button>
    </form>`);
  const codeBox = $('[data-reset-code]', root);
  const code = $('input',codeBox);
  $('[data-reset-password] [name=password]',root).addEventListener('input',()=>{
    code.value='';
    codeBox.hidden=true;
  });
  bindNewPasswordForm($('[data-reset-password]', root), 'password', async (fields, password, require_2fa) => {
    if (!codeBox.hidden && !code.value.trim()) {
      code.focus();
      throw new Error(tText('app:resetPasswordEnter2Fa'));
    }
    let result;
    try {
      result = await api('/password-reset', 'POST', {token, password, require_2fa, code:fields.get('code'), password_hint: fields.get('password_hint')});
    } catch (error) {
      if (error.data?.code === 'linkUsedOrExpired') {
        unavailable();
        return;
      }
      throw error;
    }
    if (result.factor_required) {
      codeBox.hidden = false;
      code.focus();
      return;
    }
    await complete(result);
  });
}
