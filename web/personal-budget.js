import {entryTags, tagAmount, unallocatedAmount} from './expense-tags.js';
import {subscriptionEntryBudget} from './subscription-budget.js';

export const excludedFromAutomaticBudgetTags = ['Mom', 'Day Trading', 'Gas', 'Holiday', "Mother's Day", "Father's Day", 'Halloween', 'Dad birthday', 'Meghan birthday', 'Julia birthday', 'Mom birthday', 'Dulce birthday', 'Mellisa birthday'];
// Statement dates supplied by Capital One. Future cycles fall back to the
// regular closing day of the 8th until statement dates are known.
const capitalOneCycleOverrides = {
  '2026-10': { start: '2026-10-09', end: '2026-11-07' },
  '2026-11': { start: '2026-11-08', end: '2026-12-08' }
};
export function dateKey(year, month, day) {
  const date = new Date(year, month, day);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

export function formatCycleDate(key) {
  const [year, month, day] = key.split('-').map(Number);
  return new Date(year, month - 1, day).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

export function cardDueDate(period) {
  return dateKey(period.year, period.month + 2, 2);
}

export function cardCycle(period, source) {
  const periodKey = `${period.year}-${String(period.month + 1).padStart(2, '0')}`;
  const override = source === 'CapitalOne' ? capitalOneCycleOverrides[periodKey] : null;
  if (override) return {
    ...override,
    label: `${formatCycleDate(override.start)} – ${formatCycleDate(override.end)}`,
    closingDay: Number(override.end.slice(8, 10))
  };
  const closingDay = source === 'CapitalOne' ? 8 : 5;
  const previousPeriod = new Date(period.year, period.month - 1, 1);
  const previousKey = dateKey(previousPeriod.getFullYear(), previousPeriod.getMonth(), 1).slice(0, 7);
  const previousOverride = source === 'CapitalOne' ? capitalOneCycleOverrides[previousKey] : null;
  const startingDay = previousOverride ? Number(previousOverride.end.slice(8, 10)) + 1 : closingDay + 1;
  return {
    start: dateKey(period.year, period.month, startingDay),
    end: dateKey(period.year, period.month + 1, closingDay),
    label: `${formatCycleDate(dateKey(period.year, period.month, startingDay))} – ${formatCycleDate(dateKey(period.year, period.month + 1, closingDay))}`,
    closingDay
  };
}

export function budgetRecordsForPeriod(period, entries) {
  const monthStart = dateKey(period.year, period.month, 1);
  const monthEnd = dateKey(period.year, period.month + 1, 0);
  return entries.filter(entry =>
    entry.category === 'Spent' && ['CapitalOne', 'Chase', 'Debit'].includes(entry.source) && entry.date >= monthStart && entry.date <= monthEnd
  );
}

// GAS is funded from the prior month's GAS allocation.  A tagged gas
// purchase counts toward the general spending budget only after that
// allocation has been used up, in chronological purchase order.
export function gasBudgetSpendingAmounts(records, gasBudget) {
  let remaining = Number.isFinite(Number(gasBudget)) ? Math.max(0, Number(gasBudget)) : Infinity;
  return new Map(records.filter(entry => entryTags(entry).includes('Gas')).map(entry => {
    const purchase = tagAmount(entry, 'Gas');
    const excess = Math.max(0, purchase - remaining);
    remaining = Math.max(0, remaining - purchase);
    return [entry.id, excess];
  }));
}

export function entryInCardCycle(entry, period) {
  if (!['CapitalOne', 'Chase'].includes(entry.source)) return false;
  const cycle = cardCycle(period, entry.source);
  return entry.date >= cycle.start && entry.date <= cycle.end;
}

function gasBonusFromFirstWtdc(records) {
  const firstWtdc = records.filter(entry => entry.category === 'WTDC').sort((a, b) => a.date.localeCompare(b.date))[0];
  return firstWtdc ? Math.min(91.84, Number(firstWtdc.amount)) : 0;
}

export function previousMonthKey(period) {
  const [year, month] = period.split('-').map(Number);
  const date = new Date(year, month - 2, 1);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}`;
}

export function gasSpentInMonth(period, entries) {
  return entries
    .filter(entry => entry.category === 'Spent' && entryTags(entry).includes('Gas') && entry.date?.slice(0, 7) === period)
    .reduce((total, entry) => total + (entry.tag_allocations ? tagAmount(entry, 'Gas') : Number(entry.amount)), 0);
}

function hasGasActivity(period, entries, incomeData) {
  return Boolean(incomeData[period]?.GAS) || entries.some(entry =>
    entry.date?.slice(0, 7) === period && (entry.category === 'WTDC' || (entry.category === 'Spent' && entryTags(entry).includes('Gas')))
  );
}

// The first-half GAS amount is the new month's allocation plus everything
// left from the previous month (or minus its GAS overspending).
export function gasBudgetForPeriod(period, entries, incomeData, { useSavedGas = true, visited = new Set() } = {}) {
  if (visited.has(period)) return 0;
  visited.add(period);
  const savedGas = actualMonthAmount(incomeData[period]?.GAS);
  if (useSavedGas && savedGas !== undefined) return savedGas;

  const base = gasBonusFromFirstWtdc(entries.filter(entry => entry.date?.slice(0, 7) === period));
  const priorPeriod = previousMonthKey(period);
  if (!hasGasActivity(priorPeriod, entries, incomeData)) return base;
  const carryover = gasBudgetForPeriod(priorPeriod, entries, incomeData, { visited }) - gasSpentInMonth(priorPeriod, entries);
  return Math.round((base + carryover) * 100) / 100;
}

function splitBudgetAmount(entry, gasBudgetAmounts) {
  return unallocatedAmount(entry) + (gasBudgetAmounts.get(entry.id) || 0)
    + entryTags(entry).filter(tag => !excludedFromAutomaticBudgetTags.includes(tag)).reduce((sum, tag) => sum + tagAmount(entry, tag), 0);
}

export function budgetSpendingValue(entry, gasBudgetAmounts, period, subscriptions) {
  const isEarlierCycle = ['CapitalOne', 'Chase'].includes(entry.source) && !entryInCardCycle(entry, period);
  if (isEarlierCycle && entryTags(entry).length) return null;
  if (entry.tag_allocations) return splitBudgetAmount(entry, gasBudgetAmounts);
  if (entry.budget_amount !== null && entry.budget_amount !== '' && Number.isFinite(Number(entry.budget_amount))) return Number(entry.budget_amount);
  const subscriptionBudget = subscriptionEntryBudget(entry, subscriptions);
  if (subscriptionBudget !== undefined) return subscriptionBudget;
  if (entryTags(entry).includes('Gas')) return gasBudgetAmounts.get(entry.id) || null;
  return excludedFromAutomaticBudgetTags.includes(entry.tag) ? null : Number(entry.amount);
}

export function actualMonthAmount(row) {
  const first = row?.actual_first;
  const second = row?.actual_second;
  const hasFirst = Number.isFinite(parseAmount(first)) && first !== '';
  const hasSecond = Number.isFinite(parseAmount(second)) && second !== '';
  return hasFirst || hasSecond ? (hasFirst ? parseAmount(first) : 0) + (hasSecond ? parseAmount(second) : 0) : undefined;
}

function parseAmount(value) {
  const normalized = String(value ?? '').replaceAll(',', '').trim();
  return normalized === '' ? NaN : Number(normalized);
}
