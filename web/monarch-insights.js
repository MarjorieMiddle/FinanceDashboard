import {tagAmount} from './expense-tags.js';
import {activeSubscription, subscriptionBreakdown} from './subscription-budget.js';
import {
  actualMonthAmount, previousMonthKey, budgetRecordsForPeriod,
  gasBudgetForPeriod, gasSpentInMonth, gasBudgetSpendingAmounts,
  budgetSpendingValue, entryInCardCycle, dateKey
} from './personal-budget.js';

const cents = value => Math.round(Number(value || 0) * 100);
const sum = (records, value) => records.reduce((total, record) => total + cents(value(record)), 0);
const monthLabel = month => new Date(month + '-01T12:00:00').toLocaleDateString('en-US', {month:'short', year:'numeric'});
const tagTotal = (records, tag) => sum(records.filter(entry => entry.category === 'Spent'), entry => tagAmount(entry, tag));
const localDate = value => {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : dateKey(date.getFullYear(), date.getMonth(), date.getDate());
};

export function budgetDetails(period, entries, subscriptions, incomeInputs) {
  const months = period === 'all'
    ? [...new Set([...Object.keys(incomeInputs), ...entries.map(entry => entry.date.slice(0, 7))])].sort()
    : [period];
  let available = 0, knownMonths = 0, spending = 0, subscriptionSpending = 0;
  let gasBudget = 0, gasSpent = 0, gasRemaining = null, gasKnownMonths = 0;
  let capitalOne = 0, chase = 0, debit = 0;
  for (const month of months) {
    const previous = previousMonthKey(month);
    const priorAllocation = actualMonthAmount(incomeInputs[previous]?.['Net checking']);
    if (priorAllocation !== undefined) {
      available += cents(priorAllocation);
      knownMonths++;
    }
    const priorGas = actualMonthAmount(incomeInputs[previous]?.GAS);
    const spentGas = cents(gasSpentInMonth(month, entries));
    if(priorGas !== undefined){
      gasBudget += cents(priorGas);
      gasKnownMonths++;
    }
    gasSpent += spentGas;
    gasRemaining = priorGas === undefined ? null : cents(priorGas) - spentGas;
    const [year, number] = month.split('-').map(Number);
    const selected = {year, month: number - 1};
    const rows = budgetRecordsForPeriod(selected, entries)
      .sort((a, b) => a.date.localeCompare(b.date) || a.description.localeCompare(b.description));
    // Match the Itemized Table's GAS fallback for Budget Spending. Carryover
    // itself requires the previous month's recorded actual Income Input.
    const itemizedGasBudget = priorGas ?? (gasBudgetForPeriod(previous, entries, incomeInputs) || undefined);
    const gasAmounts = gasBudgetSpendingAmounts(rows, itemizedGasBudget);
    for (const entry of rows) {
      const amount = budgetSpendingValue(entry, gasAmounts, selected, subscriptions);
      if (!Number.isFinite(amount)) continue;
      spending += cents(amount);
      if (activeSubscription(subscriptions, entry)) subscriptionSpending += cents(amount);
    }
    const cycle = entries.filter(entry => entry.category === 'Spent' && entryInCardCycle(entry, selected));
    capitalOne += sum(cycle.filter(entry => entry.source === 'CapitalOne'), entry => entry.amount);
    chase += sum(cycle.filter(entry => entry.source === 'Chase'), entry => entry.amount);
    debit += sum(rows.filter(entry => entry.source === 'Debit'), entry => entry.amount);
  }
  const completeBudget = months.length > 0 && knownMonths === months.length;
  return {available: completeBudget ? available : null, spending, subscriptionSpending,
    remaining: completeBudget ? available - spending : null,
    gasBudget: gasKnownMonths === months.length ? gasBudget : null, gasSpent,
    gasRemaining, capitalOne, chase, debit,
    budgetLabel: period === 'all' ? 'Prior-month actual Income Input across recorded months' : 'Budget from ' + monthLabel(previousMonthKey(period)) + ' Income Input'};
}

export const occasionDefinitions = [
  ['Christmas Fund','Holiday','Holiday',8,11,12],
  ["Mother's Day","Mother's Day","Mother's Day",3,5,5],
  ["Father's Day","Father's Day","Father's Day",4,6,6],
  ['Halloween','Halloween','Halloween',8,10,10],
  ['Dad birthday','Dad birthday budget','Dad birthday',2,2,3,150],
  ['Meghan birthday','Meghan birthday budget','Meghan birthday',2,2,3,25],
  ['Julia birthday','Julia birthday budget','Julia birthday',5,5,6,50],
  ['Mom birthday','Mom birthday budget','Mom birthday',7,7,8,150],
  ['Dulce birthday','Dulce bday','Dulce birthday',8,8,9,25],
  ['Mellisa birthday','Mellisa bday','Mellisa birthday',10,10,11,25]
];

export function manualOccasionSpending(adjustments, tag, firstPeriod, lastPeriod) {
  return sum(adjustments.filter(row=>row.tag===tag&&row.period>=firstPeriod&&row.period<=lastPeriod),row=>row.amount)/100;
}

export function occasionDetails(month, entries, incomeInputs, adjustments=[]) {
  const [year, number] = month.split('-').map(Number);
  const purchases = entries.filter(entry => entry.date.startsWith(String(year) + '-') && entry.date.slice(0,7) <= month);
  return occasionDefinitions.map(([name, account, tag, start, end, close]) => {
    const saved = Object.entries(incomeInputs).reduce((total, [key, rows]) => {
      const [entryYear, entryMonth] = key.split('-').map(Number);
      return entryYear === year && entryMonth >= start && entryMonth <= Math.min(end, number)
        ? total + cents(actualMonthAmount(rows[account])) : total;
    }, 0);
    const manual = cents(manualOccasionSpending(adjustments,tag,year+'-01',month));
    const spent = tagTotal(purchases, tag)+manual;
    // The HYSA reserve is released after the occasion's spending month.
    const reservePurchases = purchases.filter(entry => entry.date >= year+'-'+String(start).padStart(2,'0')+'-01');
    const reserveManual = cents(manualOccasionSpending(adjustments,tag,year+'-'+String(start).padStart(2,'0'),month));
    const remaining = number >= start && number <= close ? Math.max(0, saved - tagTotal(reservePurchases,tag)-reserveManual) : 0;
    return {name, saved, spent, manual, remaining};
  }).filter(fund => fund.saved || fund.spent || fund.remaining);
}

export function momDetails(records) {
  return {
    resolved: tagTotal(records.filter(entry => entry.resolved), 'Mom'),
    outstanding: tagTotal(records.filter(entry => !entry.resolved), 'Mom')
  };
}

export function yearlySubscriptionDetails(period, entries, subscriptions, incomeInputs) {
  const months = period === 'all'
    ? [...new Set([...Object.keys(incomeInputs), ...entries.map(entry => entry.date.slice(0,7))])].sort()
    : [period];
  const totals = new Map();
  for (const month of months) {
    const due = subscriptions.filter(subscription => subscription.due_date.slice(5,7) === month.slice(5,7));
    for (const subscription of subscriptionBreakdown(due, entries, month, 'Yearly')) {
      totals.set(subscription.name, (totals.get(subscription.name) || 0) + subscription.cents);
    }
  }
  return [...totals].map(([name, amount]) => ({name, amount}));
}

export function tradingDetails(month, currentMonth, workspace, trades, entries) {
  const history = (workspace.adjustment_history || []).slice().sort((a,b) => a.modified_at.localeCompare(b.modified_at));
  const prior = history.filter(item => localDate(item.modified_at).slice(0,7) <= month).at(-1);
  const balance = month >= currentMonth ? cents(workspace.hysa_deposit_amount)
    : prior ? cents(prior.updated_amount) : history.length ? cents(history[0].previous_amount) : null;
  const relevantEntries = entries.filter(entry => entry.date.slice(0,7) <= month);
  const expenses = month >= currentMonth ? cents(workspace.day_trading_expenses) : tagTotal(relevantEntries, 'Day Trading');
  if (!trades || balance === null) return {balance, expenses, taxReserve:null, profit:null, buffer:null};
  const eligible = trades.filter(entry => ['i','w'].includes(entry.account) && entry.date.slice(0,7) <= month);
  const ytd = sum(eligible.filter(entry => entry.date.slice(0,4) === month.slice(0,4)), entry => entry.amount);
  const taxReserve = Math.round(Math.max(0,ytd)*.15);
  return {balance, expenses, taxReserve, profit:balance-taxReserve-expenses,
    buffer:sum(eligible, entry => entry.amount)-balance};
}

export function hysaDetails(snapshot) {
  const hysa = snapshot?.values?.hysa;
  if (!Number.isFinite(hysa?.cash) || !Number.isFinite(hysa?.total_evaluation)) return null;
  const cash = cents(hysa.cash), adjusted = cents(hysa.total_evaluation);
  const details = snapshot.hysa_adjustment;
  const rows = [{name:'HYSA cash',amount:cash}];
  if (details && cents(details.total_deductions) === cash - adjusted) {
    rows.push({name:'Credit spent',amount:-cents(details.credit_spent)},
      {name:'Mom reimbursements',amount:cents(details.mom_reimbursements)},
      {name:'Spending budget',amount:-cents(details.spending_budget)},
      {name:'GAS budget',amount:-cents(details.gas_budget)},
      {name:'Subscription budget',amount:-cents(details.subscription_budget)});
    for (const [name, value] of Object.entries(details.occasion_funds || {})) {
      if (value > 0) rows.push({name:name+' reserve',amount:-cents(value)});
    }
  } else rows.push({name:'Total deductions',amount:adjusted-cash});
  rows.push({name:'Adjusted HYSA',amount:adjusted});
  return {date:snapshot.date, deductions:cash-adjusted, rows};
}
