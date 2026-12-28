import { test, expect } from '@playwright/test';
import { login, patient, hasPatient } from './e2e-helpers.js';

function blocked(reason) {
  test.skip(true, `BLOCKED: ${reason}`);
}

test.describe('Kaizentrix patient profile and consent', () => {
  test.beforeEach(async ({ page }) => {
    if (!hasPatient) blocked('authorized patient credentials are not configured');
    await login(page, patient);
  });

  test('profile page renders and loads patient data', async ({ page }) => {
    const profileResponse = page.waitForResponse((r) => r.url().includes('/patient/profile'));
    await page.goto('/profile');
    expect((await profileResponse).status()).toBe(200);
    await expect(page.getByRole('heading', { name: /your patient profile/i })).toBeVisible();
    await expect(page.getByText(/personal information/i).first()).toBeVisible();
    await expect(page.locator('input:not([type="file"])').first()).toBeVisible();
  });

  test('profile edit saves, persists after refresh, and restores original value', async ({ page }) => {
    const initialProfileResponse = page.waitForResponse((r) => r.url().includes('/patient/profile') && r.request().method() === 'GET');
    await page.goto('/profile');
    expect((await initialProfileResponse).status()).toBe(200);
    await expect(page.getByRole('button', { name: /save changes/i })).toBeEnabled();
    const city = page.getByText('City', { exact: true }).locator('..').locator('input');
    const original = await city.inputValue();
    const testValue = 'Development City';
    await city.fill(testValue);
    const [saveResponse] = await Promise.all([
      page.waitForResponse((r) => r.url().includes('/patient/profile') && r.request().method() === 'PATCH'),
      page.getByRole('button', { name: /save changes/i }).click(),
    ]);
    expect(saveResponse.status()).toBe(200);
    await page.reload();
    await expect(page.getByText('City', { exact: true }).locator('..').locator('input')).toHaveValue(testValue);
    await page.getByText('City', { exact: true }).locator('..').locator('input').fill(original);
    const [restoreResponse] = await Promise.all([
      page.waitForResponse((r) => r.url().includes('/patient/profile') && r.request().method() === 'PATCH'),
      page.getByRole('button', { name: /save changes/i }).click(),
    ]);
    expect(restoreResponse.status()).toBe(200);
  });

  test('profile validation rejects invalid input', async ({ page }) => {
    await page.goto('/profile');
    const city = page.getByText('City', { exact: true }).locator('..').locator('input');
    await city.fill('12345');
    await city.blur();
    await expect(page.getByText(/city cannot contain numbers/i)).toBeVisible();
    await expect(page.getByRole('button', { name: /save changes/i })).toBeVisible();
  });

  test('consent submission, persistence, history, and revocation work end-to-end', async ({ page }) => {
    const consentsLoaded = page.waitForResponse((r) => r.url().includes('/patient/consents') && r.request().method() === 'GET' && !r.url().includes('/documents') && !r.url().includes('/history'));
    await page.goto('/consent');
    expect((await consentsLoaded).status()).toBe(200);
    await expect(page.getByRole('heading', { name: /your data.*your choices/i })).toBeVisible();
    await expect(page.getByText(/care.*communication permissions/i)).toBeVisible();
    await expect(page.getByText(/medical record sharing consent/i).first()).toBeVisible();

    const optionalSection = page.locator('div.care-card', { hasText: 'Optional record-sharing' });
    const optionalSwitch = optionalSection.getByRole('switch').first();
    await expect(optionalSwitch).toBeVisible();

    // Ensure clean starting state if already granted
    if ((await optionalSwitch.getAttribute('aria-checked')) === 'true') {
      const [resetWithdraw] = await Promise.all([
        page.waitForResponse((r) => r.url().includes('/patient/consents/') && r.url().includes('/withdraw')),
        optionalSwitch.click(),
      ]);
      expect(resetWithdraw.status()).toBe(200);
      await expect(optionalSwitch).toHaveAttribute('aria-checked', 'false');
    }

    // 1. Grant consent
    const [grantRes] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/patient/consents') && r.request().method() === 'POST'),
      optionalSwitch.click(),
    ]);
    expect(grantRes.status()).toBe(201);
    await expect(optionalSwitch).toHaveAttribute('aria-checked', 'true');

    // 2. Verify persistence across reload and history table entry
    await page.reload();
    const optionalSwitchAfterReload = page.locator('div.care-card', { hasText: 'Optional record-sharing' }).getByRole('switch').first();
    await expect(optionalSwitchAfterReload).toHaveAttribute('aria-checked', 'true');
    const historyCard = page.locator('div.care-card', { hasText: 'Consent activity history' });
    await expect(historyCard.getByText(/Medical Record Sharing Consent/i).first()).toBeVisible();
    await expect(historyCard.getByText(/Granted/i).first()).toBeVisible();

    // 3. Revoke / withdraw consent and verify persistence + audit history
    const [withdrawRes] = await Promise.all([
      page.waitForResponse((r) => r.url().includes('/patient/consents/') && r.url().includes('/withdraw')),
      optionalSwitchAfterReload.click(),
    ]);
    expect(withdrawRes.status()).toBe(200);
    await expect(optionalSwitchAfterReload).toHaveAttribute('aria-checked', 'false');
    await page.reload();
    await expect(page.locator('div.care-card', { hasText: 'Optional record-sharing' }).getByRole('switch').first()).toHaveAttribute('aria-checked', 'false');
    await expect(page.locator('div.care-card', { hasText: 'Consent activity history' }).getByText(/Withdrawn/i).first()).toBeVisible();
  });

  test('medical intake UI route gap is confirmed without altering clinical workflows', async ({ page }) => {
    await page.goto('/medical-intake');
    await expect(page).toHaveURL(/\/(medical-intake|dashboard)$/);
    await expect(page.getByRole('heading', { name: /medical intake/i })).toHaveCount(0);
    await page.goto('/intake');
    await expect(page.getByRole('heading', { name: /medical intake/i })).toHaveCount(0);
  });

  test('unauthenticated profile access is protected', async ({ page }) => {
    const apiBase = process.env.E2E_API_BASE_URL || 'http://localhost:8000';
    await page.request.post(`${apiBase}/auth/logout`);
    await page.goto('/profile');
    await expect(page.getByRole('heading', { name: /sign in to patient portal/i })).toBeVisible();
  });
});
