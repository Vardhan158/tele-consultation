import { test, expect } from '@playwright/test';

const PLATFORM_ADMIN_EMAIL = 'platform-admin@teleconsult.local';
const PLATFORM_ADMIN_PASSWORD = 'PlatformPassword123!';
const CLINIC_ADMIN_EMAIL = 'clinic-admin@teleconsult.local';
const CLINIC_ADMIN_PASSWORD = 'AdminPassword123!';
const PATIENT_EMAIL = 'patient@teleconsult.local';
const PATIENT_PASSWORD = 'PatientPassword123!';

async function loginAs(page, email, password) {
  await page.goto('/login');
  await page.locator('input[name="email"]').fill(email);
  await page.locator('input[name="password"]').fill(password);
  await page.getByRole('button', { name: /sign in securely/i }).click();
  await page.waitForLoadState('networkidle');
}

test.describe('Platform Admin Workspace & Role-Based Routing', () => {
  test('1. Platform Admin login redirects correctly to /clinic/overview', async ({ page }) => {
    await loginAs(page, PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD);
    await expect(page).toHaveURL(/\/clinic\/overview$/);
  });

  test('2. Platform Admin dashboard loads without errors and without patient 403 calls', async ({ page }) => {
    const patientApiCalls = [];
    page.on('request', (req) => {
      if (req.url().includes('/patient/')) {
        patientApiCalls.push(req.url());
      }
    });

    await loginAs(page, PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD);
    await expect(page.getByRole('heading', { name: /Clinic Operations & Key Performance Indicators|Platform Administrator/i }).first()).toBeVisible();
    await expect(page.getByText(/unable to load your dashboard/i)).toHaveCount(0);
    expect(patientApiCalls.length).toBe(0);
  });

  test('3. Correct sidebar branding, header, and absence of Emergency SOS appear', async ({ page }) => {
    await loginAs(page, PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD);
    await expect(page.getByText(/Platform Admin Workspace/i).first()).toBeVisible();
    await expect(page.getByText(/Platform Administrator/i).first()).toBeVisible();
    await expect(page.getByRole('button', { name: /Emergency SOS/i })).toHaveCount(0);
  });

  test('4 & 5. Cancellation & Refund Policy opens and authorized policy fields are editable for Platform Admin', async ({ page }) => {
    await loginAs(page, PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD);
    await page.goto('/clinic/settings');
    await expect(page.getByText(/Cancellation/i).first()).toBeVisible();
    await expect(page.getByText(/Refund Policy/i).first()).toBeVisible();
    const fullRefundInput = page.getByLabel(/Full Refund Min Hours/i).first();
    await expect(fullRefundInput).toBeVisible();
    await expect(fullRefundInput).toBeEnabled();
    await expect(page.getByRole('button', { name: /Publish New Immutable Policy Version/i })).toBeVisible();
  });

  test('6 & 7. Clinic Admin policy fields remain read-only and unauthorized mutation is blocked', async ({ page, request }) => {
    await loginAs(page, CLINIC_ADMIN_EMAIL, CLINIC_ADMIN_PASSWORD);
    await page.goto('/clinic/settings');
    await expect(page.getByText(/Read-only view/i).first()).toBeVisible();
    const fullRefundInput = page.getByLabel(/Full Refund Min Hours/i).first();
    await expect(fullRefundInput).toBeDisabled();

    // Verify backend API 403 Forbidden for Clinic Admin
    const apiBase = process.env.E2E_API_BASE_URL || 'http://127.0.0.1:8000';
    const loginRes = await request.post(`${apiBase}/auth/login`, {
      data: { email: CLINIC_ADMIN_EMAIL, password: CLINIC_ADMIN_PASSWORD },
    });
    const { token } = await loginRes.json();
    const policyRes = await request.post(`${apiBase}/resolution/policy`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        change_note: 'Unauthorized Clinic Admin test update',
        approval_status: 'approved',
        rules: {},
      },
    });
    expect(policyRes.status()).toBe(403);
  });

  test('8. Refresh preserves the correct workspace for Platform Admin', async ({ page }) => {
    await loginAs(page, PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD);
    await expect(page).toHaveURL(/\/clinic\/overview$/);
    await page.reload();
    await expect(page).toHaveURL(/\/clinic\/overview$/);
    await expect(page.getByText(/Platform Admin Workspace/i).first()).toBeVisible();
  });

  test('9. Direct unauthorized routes (/dashboard) are blocked and redirected to /clinic/overview for Platform Admin', async ({ page }) => {
    await loginAs(page, PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD);
    await page.goto('/dashboard');
    await expect(page).toHaveURL(/\/clinic\/overview$/);
  });

  test('10. Patient role remains unaffected and accesses Patient Dashboard', async ({ page }) => {
    await loginAs(page, PATIENT_EMAIL, PATIENT_PASSWORD);
    await expect(page).toHaveURL(/\/dashboard$/);
    await expect(page.getByText(/Patient Portal/i).first()).toBeVisible();
  });

  test('12. Responsive layouts work correctly across viewports', async ({ page }) => {
    await loginAs(page, PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD);
    const widths = [1920, 1440, 1280, 1024, 768, 390];
    for (const width of widths) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await page.waitForTimeout(100);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
      expect(overflow, `Overflow detected at ${width}px`).toBe(false);
    }
  });
});
