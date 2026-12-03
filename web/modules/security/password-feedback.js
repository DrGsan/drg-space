import {tHtml,tText} from '../../core/i18n.js';
import {$,formBind} from '../../core/ui.js';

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
  return {tooLong, score: checks.filter(Boolean).length, valid: checks.every(Boolean), canUseFactor: length >= 8 && !tooLong};
}

function setStatus(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

export function newPasswordFields({name, newLabel, repeatLabel}) {
  return `<label>${tHtml(newLabel)}<input name="${name}" type="password" required autocomplete="new-password" aria-describedby="new-password-requirements new-password-strength new-password-error"></label>
      <div class="new-password-strength" data-password-level="empty">
        <div class="new-password-bars" aria-hidden="true">${'<span></span>'.repeat(5)}</div>
        <p id="new-password-strength" role="status"></p>
      </div>
      <p class="hint password-factor-option" data-password-factor role="status" hidden></p>
      <label>${tHtml(repeatLabel)}<input name="repeat" type="password" required autocomplete="new-password" aria-describedby="new-password-match new-password-error"></label>
      <p class="new-password-match" id="new-password-match" role="status"></p>
      <p class="error" role="alert" id="new-password-error" hidden></p>`;
}

export function bindNewPasswordForm(form, name, submit) {
  const password = form.elements.namedItem(name);
  const repeat = form.elements.repeat;
  const message = $('#new-password-error', form);
  const strength = $('#new-password-strength', form);
  const bars = $('.new-password-bars', form);
  const match = $('#new-password-match', form);
  const option = $('[data-password-factor]', form);
  const button = $('button[type=submit]', form);
  const originalLabel = button.textContent;
  const updateFeedback = () => {
    const {tooLong, score, valid, canUseFactor} = inspectPassword(password.value);
    const labels = ['app:newPasswordVeryWeak', 'app:newPasswordWeak', 'app:newPasswordMedium',
      'app:newPasswordIncomplete', 'app:newPasswordMeetsRequirements'];
    const level = password.value ? Math.max(1,score) : 0;
    const label = tooLong ? 'app:newPasswordTooLong' : labels[Math.max(0,level-1)];
    bars.parentElement.dataset.passwordLevel = level || 'empty';
    Array.from(bars.children).forEach((bar, index) => bar.classList.toggle('filled', index < level));
    setStatus(strength, password.value ? tText(label) : '');
    option.hidden = valid || !canUseFactor;
    setStatus(option, option.hidden ? '' : tText('app:newPasswordFactorOption'));
    setStatus(button, option.hidden ? originalLabel : tText('app:continueWith2Fa'));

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
    field.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.isComposing && !option.hidden) {
        event.preventDefault();
        button.focus();
      }
    });
  }
  updateFeedback();
  formBind(form, async fields => {
    message.hidden = true;
    updateFeedback();
    const value = fields.get(name);
    const {valid, tooLong, canUseFactor} = inspectPassword(value);
    if (!valid && !canUseFactor) {
      message.textContent = tText(tooLong ? 'app:newPasswordTooLong' : 'app:newPasswordRequirements');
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
      await submit(fields, value, !valid);
    } catch (error) {
      message.textContent = error.message;
      message.hidden = false;
    }
  });
}
