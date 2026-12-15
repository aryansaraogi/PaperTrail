import { describe, expect, it } from 'vitest';
import { query } from './api';
import { formatCell, formatDuration, label } from './format';
import { describeCron, describeParams } from './reports';

describe('formatCell', () => {
  it('groups amounts the Indian way, always with two decimals', () => {
    expect(formatCell(125000, 'total_amount')).toBe('1,25,000.00');
    expect(formatCell(0, 'tax_amount')).toBe('0.00');
  });
  it('leaves quantities and counts without forced decimals', () => {
    expect(formatCell(10, 'quantity')).toBe('10');
    expect(formatCell(2.5, 'quantity')).toBe('2.5');
    expect(formatCell(7, 'invoice_count')).toBe('7');
    expect(formatCell(2, 'spend_rank')).toBe('2');
    expect(formatCell(18, 'tax_rate')).toBe('18');
    expect(formatCell(2026, 'year')).toBe('2026');
    expect(formatCell(12.5, 'average')).toBe('12.50');
  });
  it('does not shift dates with the time zone', () => {
    expect(formatCell('2026-11-05')).toBe('5 Nov 2026');
  });
  it('shows a dash for missing values', () => {
    for (const value of [null, undefined, '', []]) expect(formatCell(value)).toBe('—');
  });
});

describe('label', () => {
  it.each([
    ['vendor_id', 'Vendor'],
    ['po_number', 'PO number'],
    ['gstin', 'GSTIN'],
    ['purchase_order_items', 'Purchase order items'],
  ])('%s reads as %s', (name, expected) => expect(label(name)).toBe(expected));
});

describe('schedules', () => {
  it.each([
    ['0 8 * * *', 'Every day at 08:00'],
    ['30 17 * * fri', 'Every Friday at 17:30'],
    ['0 8 * * 7', 'Every Sunday at 08:00'],
    ['0 8 1 * *', 'On day 1 of each month at 08:00'],
    ['*/5 * * * *', '*/5 * * * *'],
  ])('%s reads as %s', (cron, expected) => expect(describeCron(cron)).toBe(expected));
  it('names relative periods', () => {
    expect(describeParams({ period: 'last_month' })).toBe('Last month');
    expect(describeParams({ month: '2026-11' })).toBe('2026-11');
  });
});

it('formats durations', () => {
  expect(formatDuration(900)).toBe('1 s');
  expect(formatDuration(125_000)).toBe('2 min 5 s');
});

it('leaves empty filters out of the query string', () => {
  expect(query({ status: '', page: 1, sort: undefined, resolved: false })).toBe(
    '?page=1&resolved=false',
  );
  expect(query({ status: '' })).toBe('');
});
