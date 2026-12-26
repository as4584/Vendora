/** Scan-to-organize in a real browser: screens don't bleed through, and offline work syncs itself. */
import { test, expect, type Page } from '@playwright/test';
import fixtures from './visual/fixtures.json';

const tee = {
  id: 'tee', name: 'Black Tee', rsq_code: 'RSQ-000001', sku: 'TSH-BLK-M-0001', upc: null, serial_number: null, size: 'M',
  color: 'Black', status: 'in_stock', quantity: 24, sold: 3, buy_price: '6.00', expected_sell_price: '25.00', codes: [],
  levels: [{ location_id: 'a1', quantity: 10 }],
};
const shelf = (id: string, code: string, barcode: string) => ({ id, code, name: null, barcode, units: 0, products: 0 });
const index = {
  generated_at: '', rules: [], items: [tee],
  locations: [shelf('a1', 'A01-A1', 'RSL-AAAAAA'), shelf('b2', 'A01-B2', 'RSL-BBBBBB')],
};

async function open(page: Page, movement: () => boolean) {
  const sent: { client_request_id: string; quantity: number }[] = [];
  await page.addInitScript((sub) => {
    localStorage.setItem('vendora_access_token', `x.${btoa(JSON.stringify({ sub })).replace(/=+$/, '')}.x`);
    localStorage.setItem(`vendora.onboarded.${sub}`, '1');
  }, fixtures.me.id);
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/inventory/movements')) {
      sent.push(route.request().postDataJSON());
      if (!movement()) return route.abort('connectionfailed');
    }
    const body = path.endsWith('/auth/me') ? fixtures.me : path.endsWith('/scan-index') ? index
      : path.endsWith('/dashboard') ? fixtures.dashboard : path.endsWith('/inventory') ? fixtures.inventory : {};
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await page.goto('/');
  await page.getByText('More', { exact: true }).click();
  await page.getByText('Find, sell or add inventory', { exact: true }).click();
  await expect(page.getByLabel('Barcode', { exact: true })).toBeVisible();
  return sent;
}
async function scan(page: Page, code: string) {
  await page.getByLabel('Barcode', { exact: true }).fill(code);
  await page.getByLabel('Barcode', { exact: true }).press('Enter');
}

test('only the open screen is on screen', async ({ page }) => {
  await open(page, () => true);
  await expect(page.getByText('Start here', { exact: true })).toBeHidden();
  await scan(page, 'RSQ-000001');
  await expect(page.getByText('Product identified')).toBeVisible();
  await page.screenshot({ path: test.info().outputPath('scan-result.png') });
});

test('a move whose request was dropped syncs by itself, once', async ({ page }) => {
  let up = false;
  const sent = await open(page, () => up);
  await scan(page, 'RSQ-000001');
  await page.getByText('Put on another shelf', { exact: true }).click();
  await scan(page, 'RSL-BBBBBB');
  await page.getByLabel('Quantity for Black Tee').fill('4');
  await page.getByText('Confirm', { exact: true }).click();
  await expect(page.getByText('Saved on this phone, will sync')).toBeVisible();
  up = true; // the app never noticed being offline: nothing but the retry can send this
  await expect(page.getByText(/Syncing/)).toHaveCount(0, { timeout: 20_000 });
  const done = sent.length;
  expect(done).toBeGreaterThan(1);
  expect(new Set(sent.map(m => m.client_request_id)).size).toBe(1);
  await scan(page, 'RSQ-000001');
  await expect(page.getByText('A01-B2: 4')).toBeVisible();
  expect(sent.length).toBe(done);
});
