import {tHtml} from '../../core/i18n.js';
import {$, date, esc} from '../../core/ui.js';

export function placementHeaders(confirmation) {
  return {'X-DRG-File-Placement': confirmation};
}

export function confirmPlacement(dates, ctx) {
  if (!dates.length) return Promise.resolve(true);
  return new Promise(resolve => {
    const formatted = dates.map(value => esc(date(value))).join(', ');
    const dialog = ctx.modal(`<h2>${tHtml('files:placementTitle')}</h2>
      <p>${tHtml('files:placementDescription', {date: formatted})}</p>
      <div class="share-actions">
        <button type="button" class="primary" data-placement-confirm>${tHtml('files:placementContinue')}</button>
        <button type="button" class="text-link" data-placement-cancel>${tHtml('common:cancel')}</button>
      </div>`);
    const close = () => $('.modal-close', dialog).click();
    dialog.addEventListener('close', () => resolve(false), {once: true});
    $('[data-placement-confirm]', dialog).onclick = () => { resolve(true);close(); };
    $('[data-placement-cancel]', dialog).onclick = close;
  });
}

export async function reviewInsertion(ctx, parent_id, items, path = '/files/placement-preview', headers = {}) {
  const plan = await ctx.api(path, 'POST', {parent_id, items}, true, headers);
  return await confirmPlacement(plan.delete_dates, ctx) ? plan.confirmations : null;
}

export function placementChanged(error) {
  return error.status === 409 && (error.code ?? error.data?.code) === 'filePlacementChanged';
}
