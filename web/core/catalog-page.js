const pageSize = 10;

// Keep the range and the rendered rows in sync when a filter shrinks the list.
export function catalogPage(entries, requested = 0) {
  const last = Math.ceil(entries.length / pageSize) - 1;
  const page = Math.max(0, Math.min(requested, last));
  const start = page * pageSize;
  const end = Math.min(start + pageSize, entries.length);
  return {page, start, end, items: entries.slice(start, end), hasPrevious: page > 0, hasNext: end < entries.length};
}
