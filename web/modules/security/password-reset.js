import {tHtml,tText} from '../../core/i18n.js';
import {$,esc,formBind} from '../../core/ui.js';

function inspectPassword(password) {
  const length = Array.from(password).length;
  const tooLong = length > 256;
  const checks = [
    length >= 12 && !tooLong,
    /\p{Lowercase}/u.test(password),
    /\p{Uppercase}/u.test(password),
    /\p{Nd}/u.test(password),
    /[\p{P}\p{S}]/u.test(password),
  ];
  return {tooLong, score: checks.filter(Boolean).length, valid: checks.every(Boolean)};
}

function setStatus(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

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
      <label>${tHtml('app:newPassword')}<input name="password" type="password" required autocomplete="new-password" aria-describedby="reset-password-requirements reset-password-strength reset-password-error"></label>
      <div class="reset-password-strength" data-password-level="empty">
        <div class="reset-password-bars" aria-hidden="true">${'<span></span>'.repeat(5)}</div>
        <p id="reset-password-strength" role="status"></p>
      </div>
      <label>${tHtml('app:repeatPassword')}<input name="repeat" type="password" required autocomplete="new-password" aria-describedby="reset-password-match reset-password-error"></label>
      <p class="reset-password-match" id="reset-password-match" role="status"></p>
      <details>
        <summary>${tHtml('app:hintOptional')}</summary>
        <label>${tHtml('app:passwordHintOptional')}<input name="password_hint" maxlength="200" autocomplete="off" placeholder="${tHtml('app:doNotEnterThePasswordItself')}"></label>
      </details>
      <p class="error" role="alert" id="reset-password-error" hidden></p>
      <button class="primary" type="submit">${tHtml('app:saveNewPassword')}</button>
    </form>`);
  const form = $('[data-reset-password]', root);
  const {password, repeat} = form.elements;
  const message = $('#reset-password-error', form);
  const strength = $('#reset-password-strength', form);
  const bars = $('.reset-password-bars', form);
  const match = $('#reset-password-match', form);
  const updateFeedback = () => {
    const {tooLong, score, valid} = inspectPassword(password.value);
    const level = valid ? 'valid' : score >= 3 && !tooLong ? 'partial' : 'weak';
    const label = tooLong ? 'app:resetPasswordTooLong' : {
      valid: 'app:resetPasswordMeetsRequirements',
      partial: 'app:resetPasswordIncomplete',
      weak: 'app:resetPasswordWeak',
    }[level];
    bars.parentElement.dataset.passwordLevel = password.value ? level : 'empty';
    Array.from(bars.children).forEach((bar, index) => bar.classList.toggle('filled', index < score));
    setStatus(strength, password.value ? tText(label) : '');

    const matching = repeat.value && repeat.value === password.value;
    match.dataset.match = repeat.value ? (matching ? 'yes' : 'no') : '';
    repeat.setAttribute('aria-invalid', String(Boolean(repeat.value && !matching)));
    setStatus(match, repeat.value ? tText(matching ? 'app:passwordsMatch' : 'app:passwordsDoNotMatch') : '');
  };
  for (const field of [password, repeat]) {
    const onEdit = () => {
      message.hidden = true;
      updateFeedback();
    };
    field.addEventListener('input', onEdit);
    field.addEventListener('change', onEdit);
  }
  updateFeedback();
  formBind(form, async fields => {
    message.hidden = true;
    updateFeedback();
    const value = fields.get('password');
    const {valid, tooLong} = inspectPassword(value);
    if (!valid) {
      message.textContent = tText(tooLong ? 'app:resetPasswordTooLong' : 'app:resetPasswordRequirements');
      message.hidden = false;
      password.focus();
      return;
    }
    if (value !== fields.get('repeat')) {
      if (!repeat.value) {
        message.textContent = tText('app:passwordsDoNotMatch');
        message.hidden = false;
      }
      repeat.focus();
      return;
    }
    try {
      await api('/password-reset', 'POST', {token, password: value, password_hint: fields.get('password_hint')});
    } catch (error) {
      if (error.data?.code === 'linkUsedOrExpired') {
        unavailable();
        return;
      }
      message.textContent = error.message;
      message.hidden = false;
      password.focus();
      return;
    }
    await complete();
  });
}
