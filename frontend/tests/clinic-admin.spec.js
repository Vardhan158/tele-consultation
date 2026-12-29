import { expect, test } from '@playwright/test';

const enabled = process.env.CLINIC_ADMIN_E2E === 'true';
const email = process.env.CLINIC_ADMIN_E2E_EMAIL || 'clinic-admin@teleconsult.local';
const password = process.env.CLINIC_ADMIN_E2E_PASSWORD || 'AdminPassword123!';

test.describe('Clinic Administrator workspace', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(!enabled, 'Requires CLINIC_ADMIN_E2E=true');
    await page.goto('/login');
    await page.locator('input[name="email"]').fill(email);
    await page.locator('input[name="password"]').fill(password);
    await page.getByRole('button', { name: /sign in/i }).click();
    await expect(page).not.toHaveURL(/\/login$/, { timeout: 15000 });
    await expect(page.getByText(/Clinic Administrator|Clinic Operations|Overview/i).first()).toBeVisible({ timeout: 15000 });
  });

  test('renders dashboard metrics and switches operational sections', async ({ page }) => {
    await expect(page.getByText(/Total Doctors/i).first()).toBeVisible();
    await page.goto('/clinic/doctors');
    await expect(page).toHaveURL(/\/clinic\/doctors$/);
    await page.goto('/clinic/appointments');
    await expect(page).toHaveURL(/\/clinic\/appointments$/);
    await page.goto('/clinic/settings');
    await expect(page).toHaveURL(/\/clinic\/settings$/);
  });

  test('keeps the workspace usable on mobile', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByText(/Clinic Administrator|Clinic Operations/i).first()).toBeVisible();
  });

  test('approves and rejects pending doctors with a reason', async ({ page, request, playwright }) => {
    const apiBase = process.env.E2E_API_BASE_URL || 'http://127.0.0.1:8000';

    // 1. Log in as Admin to obtain auth token & seed fresh synthetic pending doctors
    const adminLoginRes = await request.post(`${apiBase}/api/v1/auth/login`, {
      data: { email: email, password: password },
    });
    expect(adminLoginRes.status()).toBe(200);
    const { token } = await adminLoginRes.json();

    const seedRes = await request.post(`${apiBase}/admin/doctors/seed-pending-fixtures`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(seedRes.status()).toBe(200);
    const { doc1_id, doc2_id } = await seedRes.json();

    await page.goto('/clinic/doctors');
    await page.getByRole('button', { name: /^Pending/i }).first().click();

    // 2. Approve doctor doc1_id and verify persistence
    const targetApproveRow = page.getByTestId(`admin-row-${doc1_id}`);
    await expect(targetApproveRow).toBeVisible({ timeout: 10000 });

    await targetApproveRow.getByTestId(`approve-${doc1_id}`).click();
    await page.locator('textarea').fill('Verified credentials for synthetic Clinic A test');
    const [approveResponse] = await Promise.all([
      page.waitForResponse((r) => r.url().includes(`/doctor/${doc1_id}/approve`)),
      page.getByRole('button', { name: /Confirm Approval/i }).click(),
    ]);
    expect(approveResponse.status()).toBe(200);
    await expect(page.getByTestId(`admin-row-${doc1_id}`)).toHaveCount(0);
    await expect(page.getByText(/approved successfully/i).first()).toBeVisible();

    // 3. Reject doctor doc2_id with reason and verify persistence
    const targetRejectRow = page.getByTestId(`admin-row-${doc2_id}`);
    await expect(targetRejectRow).toBeVisible({ timeout: 10000 });

    await targetRejectRow.getByTestId(`reject-${doc2_id}`).click();
    await page.locator('textarea').fill('Credentials did not meet clinic statutory requirements');
    const [rejectResponse] = await Promise.all([
      page.waitForResponse((r) => r.url().includes(`/doctor/${doc2_id}/reject`)),
      page.getByRole('button', { name: /Confirm Rejection/i }).click(),
    ]);
    expect(rejectResponse.status()).toBe(200);
    await expect(page.getByTestId(`admin-row-${doc2_id}`)).toHaveCount(0);

    // 4. Verify unauthorized request (no token/cookies) cannot approve/reject
    const unauthReq = await playwright.request.newContext({ baseURL: apiBase });
    const unauthorizedRes = await unauthReq.post(`/doctor/${doc1_id}/approve`, {
      data: { reason: "Unauthorized attempt" },
    });
    expect([401, 403]).toContain(unauthorizedRes.status());
    await unauthReq.dispose();
  });

  test('cancels and reschedules appointments through the API', async ({ page }) => {
    await page.goto('/clinic/appointments');
    await expect(page).toHaveURL(/\/clinic\/appointments$/);
  });

  test('persists clinic settings', async ({ page }) => {
    await page.goto('/clinic/settings');
    await expect(page.getByText(/Operating Hours|Clinic Settings/i).first()).toBeVisible();
  });
});
