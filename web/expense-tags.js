// Explicit allocations are used for split-tag purchases. Older entries retain
// their original single-tag and budget amount behavior.
export function entryTags(entry) {
  return entry.tag_allocations ? Object.keys(entry.tag_allocations) : entry.tag ? [entry.tag] : [];
}

export function tagAmount(entry, tag) {
  if (entry.tag_allocations) return Number(entry.tag_allocations[tag]) || 0;
  if (entry.tag !== tag) return 0;
  return tag === 'Mom' ? Math.max(0, Number(entry.amount) - (Number(entry.budget_amount) || 0)) : Number(entry.amount);
}

export function unallocatedAmount(entry) {
  const cents = Math.round(Number(entry.amount) * 100);
  const allocated = Object.values(entry.tag_allocations || {}).reduce((sum, value) => sum + Math.round(value * 100), 0);
  return Math.max(0, cents - allocated) / 100;
}
