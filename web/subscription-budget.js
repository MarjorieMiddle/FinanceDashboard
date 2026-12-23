// The saved due date is also the first month of the recurring subscription.
const key = value => String(value || '').toLowerCase().replace(/[^a-z0-9]/g, '');
export function matchesSubscription(subscription, description) {
  const merchant = key(subscription.description.replace(/\s*\([^)]*\)/g, ''));
  return merchant.length > 2 && key(description).includes(merchant);
}

export function activeSubscription(subscriptions, entry) {
  if (entry.category !== 'Spent') return undefined;
  return subscriptions.filter(subscription => subscription.due_date.slice(0, 7) <= entry.date.slice(0, 7)
    && matchesSubscription(subscription, entry.description))
    .sort((a, b) => b.description.length - a.description.length)[0];
}

export function defaultSubscriptionBudget(subscription) {
  return key(subscription.description) === 'chatgpt' ? 10 : Number(subscription.amount);
}

export function subscriptionEntryBudget(entry, subscriptions) {
  const subscription = activeSubscription(subscriptions, entry);
  if (!subscription) return undefined;
  return entry.budget_amount ?? defaultSubscriptionBudget(subscription);
}

// Use the most recent matching budget through the requested month. New
// subscriptions without a charge yet use their default budget.
export function subscriptionBudget(subscription, entries, period) {
  const latest = entries.filter(entry => entry.category === 'Spent'
    && entry.date.slice(0, 7) >= subscription.due_date.slice(0, 7)
    && entry.date.slice(0, 7) <= period && matchesSubscription(subscription, entry.description))
    .sort((a, b) => b.date.localeCompare(a.date)
      || Number(b.budget_amount != null) - Number(a.budget_amount != null)
      || Number(b.amount) - Number(a.amount))[0];
  return latest?.budget_amount ?? defaultSubscriptionBudget(subscription);
}

export function subscriptionBreakdown(subscriptions, entries, period, cadence = 'Monthly', startDay = 1, endDay = 31) {
  return subscriptions.filter(subscription => {
    const dueDate = subscription.due_date;
    const day = Number(dueDate?.slice(8, 10));
    return subscription.cadence === cadence && dueDate && dueDate.slice(0, 7) <= period
      && day >= startDay && day <= endDay && Number.isInteger(day);
  }).map(subscription => ({
    name: subscription.description,
    cents: Math.round(subscriptionBudget(subscription, entries, period) * 100)
  }));
}

export function subscriptionTotal(subscriptions, entries, period, cadence = 'Monthly', startDay = 1, endDay = 31) {
  const cents = subscriptionBreakdown(subscriptions, entries, period, cadence, startDay, endDay)
    .reduce((total, subscription) => total + subscription.cents, 0);
  return cents / 100;
}

export function missingSubscriptions(subscriptions, charges, period) {
  return subscriptions.filter(subscription => {
    const start = subscription.due_date.slice(0, 7);
    return start <= period && (subscription.cadence === 'Monthly' || start.slice(5) === period.slice(5))
      && !charges.some(entry => entry.date.slice(0, 7) === period && matchesSubscription(subscription, entry.description));
  });
}
