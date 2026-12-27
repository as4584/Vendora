import { parseMoney } from '../utils/money';
import { parseScaled, toCents } from '../utils/checkout';
import { parseAmountCents } from '../components/InvoicePayments';
import { buyCheck } from '../utils/buyCheck';
import { buildBulkPayload } from '../components/BulkEditSheet';

it.each([
  ['12', 12], ['12.', 12], ['.5', 0.5], ['12.50', 12.5], ['12,50', 12.5], ['12,5', 12.5], ['$1,250', 1250], [' $ 1,250.50 ', 1250.5],
  ['1.250,50', 1250.5], ['1,250,000', 1250000], ['-4', -4], ['-$4,50', -4.5], ['0', 0],
])('reads %s as %d', (text, amount) => expect(parseMoney(text)).toBe(amount));

it.each(['', '$', '.', '-', 'abc', '1.250', '1,2,50', '0,123', '12.3456', '2 5', '1e2', '1$0'])('does not guess at "%s"', text => {
  expect(parseMoney(text)).toBeNull();
});

it('reads typed amounts the same way everywhere', () => {
  expect(parseAmountCents('12,50')).toBe(1250);
  expect(parseAmountCents('1,2,50')).toBeNull();
  const summary = { low: '40', median: '50', high: '60' };
  expect(buyCheck(summary, '12,50')).toEqual(buyCheck(summary, '12.50'));
  const form = { priceMode: 'set' as const, price: '12,50', cost: '1,250', category: '', platform: '', status: null };
  expect(buildBulkPayload(form)).toEqual(buildBulkPayload({ ...form, price: '12.5', cost: '1250' }));
  expect(toCents('1,250')).toBe(125000);
  expect(toCents('12,50')).toBe(1250);
  expect(parseScaled('8,875', 3)).toBe(8875); // a tax rate
});
