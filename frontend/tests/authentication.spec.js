import { test, expect } from '@playwright/test';

const patient = {
  email: process.env.E2E_PATIENT_EMAIL,
  password: process.env.E2E_PATIENT_PASSWORD,
};
const registration = {
  full_name: process.env.E2E_REGISTRATION_NAME,
  mobile_number: process.env.E2E_REGISTRATION_MOBILE,
  email: process.env.E2E_REGISTRATION_EMAIL,
  password: process.env.E2E_REGISTRATION_PASSWORD,
};

function blocked(testInfo, reason) {
  testInfo.skip(true, `BLOCKED: ${reason}`);
}

test.describe('Kaizentrix patient authentication', () => {
  test('registration page renders required fields', async ({ page }) => {
    await page.goto('/register');
    await expect(page.locator('input[name="full_name"]')).toBeVisible();
    await expect(page.locator('input[name="mobile_number"]')).toBeVisible();
    await expect(page.locator('input[name="email"]')).toBeVisible();
    await expect(page.locator('input[name="password"]')).toBeVisible();
    await expect(page.locator('input[name="confirm_password"]')).toBeVisible();
    await expect(page.locator('input[name="terms_accepted"]')).toBeVisible();
  });

  test('registration required-field validation', async ({ page }) => {
    await page.goto('/register');
    await page.getByRole('button', { name: 'Create Account' }).click();
    await expect(page.locator('input[name="full_name"]')).toHaveAttribute('required', '');
    await expect(page.locator('input[name="email"]')).toHaveAttribute('required', '');
  });

  test('registration with isolated development data', async ({ page }) => {
    if (!Object.values(registration).every(Boolean)) {
      blocked(test, 'E2E_REGISTRATION_* development data is not configured');
    }
    const regEmail = `reg_test_${Date.now()}@teleconsult.local`;
    await page.goto('/register');
    await page.locator('input[name="full_name"]').fill(registration.full_name);
    await page.locator('input[name="mobile_number"]').fill(registration.mobile_number);
    await page.locator('input[name="email"]').fill(regEmail);
    await page.locator('input[name="password"]').fill(registration.password);
    await page.locator('input[name="confirm_password"]').fill(registration.password);
    await page.locator('input[name="terms_accepted"]').check();
    const responsePromise = page.waitForResponse((response) => response.url().includes('/auth/register'));
    await page.getByRole('button', { name: 'Create Account' }).click();
    const response = await responsePromise;
    expect([200, 201]).toContain(response.status());
    await expect(page.getByRole('heading', { name: /6-digit security code/i })).toBeVisible();
  });

  test('OTP verification uses only an approved development code', async ({ page }) => {
    if (!Object.values(registration).every(Boolean) || !process.env.E2E_OTP) {
      blocked(test, 'approved E2E registration data and OTP are not configured');
    }
    const apiBase = process.env.E2E_API_BASE_URL || 'http://127.0.0.1:8000';
    const testEmail = `otp_test_${Date.now()}@teleconsult.local`;
    await page.goto('/register');
    await page.locator('input[name="full_name"]').fill(registration.full_name);
    await page.locator('input[name="mobile_number"]').fill(registration.mobile_number);
    await page.locator('input[name="email"]').fill(testEmail);
    await page.locator('input[name="password"]').fill(registration.password);
    await page.locator('input[name="confirm_password"]').fill(registration.password);
    await page.locator('input[name="terms_accepted"]').check();
    const regPromise = page.waitForResponse((response) => response.url().includes('/auth/register'));
    await page.getByRole('button', { name: 'Create Account' }).click();
    expect([200, 201]).toContain((await regPromise).status());
    await expect(page.getByRole('heading', { name: /6-digit security code/i })).toBeVisible();

    // 1. Invalid OTP is rejected without verifying the account
    const invalidOtp = process.env.E2E_OTP === '000000' ? '111111' : '000000';
    for (let i = 0; i < invalidOtp.length; i += 1) {
      await page.locator('input[inputmode="numeric"]').nth(i).fill(invalidOtp[i]);
    }
    const invalidPromise = page.waitForResponse((response) => response.url().includes('/auth/verify-email'));
    await page.getByRole('button', { name: /verify/i }).click();
    expect((await invalidPromise).status()).toBe(400);
    await expect(page.getByText(/invalid verification code|verification failed/i)).toBeVisible();

    // 2. Valid authorized development OTP verifies and establishes authenticated session
    const digits = String(process.env.E2E_OTP).split('');
    for (let i = 0; i < digits.length; i += 1) {
      await page.locator('input[inputmode="numeric"]').nth(i).fill(digits[i]);
    }
    const validPromise = page.waitForResponse((response) => response.url().includes('/auth/verify-email'));
    await page.getByRole('button', { name: /verify/i }).click();
    expect((await validPromise).status()).toBe(200);
    await expect(page).not.toHaveURL(/\/(register|login)$/);
    await expect(page.getByRole('main')).toBeVisible();

    // 3. Reused OTP cannot be verified a second time
    const reuseRes = await page.request.post(`${apiBase}/auth/verify-email`, {
      data: { email: testEmail, code: process.env.E2E_OTP },
    });
    expect(reuseRes.status()).toBe(400);
  });

  test('authorized login, API status, dashboard, refresh, logout, and protection', async ({ page }) => {
    if (!patient.email || !patient.password) blocked(test, 'authorized patient credentials are not configured');
    await page.goto('/login');
    await page.locator('input[name="email"]').fill(patient.email);
    await page.locator('input[name="password"]').fill(patient.password);
    const loginResponse = page.waitForResponse((response) => response.url().includes('/auth/login'));
    await page.getByRole('button', { name: /sign in securely/i }).click();
    expect((await loginResponse).status()).toBe(200);
    await expect(page).not.toHaveURL(/\/login$/);
    await expect(page.getByRole('main')).toBeVisible();
    await expect(page.locator('body')).not.toContainText(patient.password);
    await page.reload();
    await expect(page).not.toHaveURL(/\/login$/);
    await expect(page.getByRole('main')).toBeVisible();
    await page.locator('header button[aria-haspopup="true"]').first().click();
    await page.getByRole('button', { name: /sign out/i }).click();
    await expect(page).toHaveURL(/\/$/);
    await page.goto('/profile');
    await expect(page.getByRole('heading', { name: /sign in to patient portal/i })).toBeVisible();
  });

  test('incorrect password is rejected without exposing credentials', async ({ page }) => {
    if (!patient.email || !patient.password) blocked(test, 'authorized patient email is not configured');
    await page.goto('/login');
    await page.locator('input[name="email"]').fill(patient.email);
    await page.locator('input[name="password"]').fill(`${patient.password}-incorrect`);
    const responsePromise = page.waitForResponse((response) => response.url().includes('/auth/login'));
    await page.getByRole('button', { name: /sign in securely/i }).click();
    expect((await responsePromise).status()).toBe(401);
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByText(/unable to authenticate/i)).toBeVisible();
    await expect(page.getByText(/unable to authenticate/i)).not.toContainText(patient.password);
  });
});
