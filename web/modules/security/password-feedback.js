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
  return {tooLong, score: checks.filter(Boolean).length, valid: checks.every(Boolean)};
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
  const updateFeedback = () => {
    const {tooLong, score, valid} = inspectPassword(password.value);
    const level = valid ? 'valid' : score >= 3 && !tooLong ? 'partial' : 'weak';
    const label = tooLong ? 'app:newPasswordTooLong' : {
      valid: 'app:newPasswordMeetsRequirements',
      partial: 'app:newPasswordIncomplete',
      weak: 'app:newPasswordWeak',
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
    const value = fields.get(name);
    const {valid, tooLong} = inspectPassword(value);
    if (!valid) {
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
      await submit(fields, value);
    } catch (error) {
      message.textContent = error.message;
      message.hidden = false;
    }
  });
}
