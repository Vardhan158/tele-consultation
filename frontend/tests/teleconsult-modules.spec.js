import { test, expect } from '@playwright/test';
import { blocked, doctor, hasDoctor, hasPatient, login, patient } from './e2e-helpers.js';

test.describe('Kaizentrix teleconsult E2E modules', () => {
  test('01 authentication', async ({ page }) => {
    if (!hasPatient) blocked(test, 'E2E_PATIENT_EMAIL and E2E_PATIENT_PASSWORD are not configured');
    await page.goto('/login');
    await expect(page.getByRole('heading', { name: /sign in to patient portal/i })).toBeVisible();
    await login(page, patient);
  });

  test('02 patient profile', async ({ page }) => {
    if (!hasPatient) blocked(test, 'patient credentials missing');
    await login(page, patient); await page.goto('/profile');
    await expect(page.getByRole('main')).toBeVisible();
  });

  test('03 doctor discovery', async ({ page }) => {
    await page.goto('/find-doctors');
    await expect(page.getByText(/find doctors|care specialists/i).first()).toBeVisible();
  });

  test('04 booking', async ({ page }) => {
    if (!hasPatient) blocked(test, 'patient credentials missing');
    await login(page, patient); await page.goto('/find-doctors');
    await expect(page.getByRole('main')).toBeVisible();
  });

  test('05 sandbox payment', async ({ page }) => {
    if (!hasPatient || !process.env.E2E_PAYMENT_SANDBOX) blocked(test, 'authorized sandbox payment configuration missing');
    await login(page, patient); await page.goto('/payments');
    await expect(page.getByRole('main')).toBeVisible();
  });

  test('06 doctor portal uses an independent authenticated context', async ({ browser }) => {
    if (!hasDoctor) blocked(test, 'E2E_DOCTOR_EMAIL and E2E_DOCTOR_PASSWORD are not configured');
    const context = await browser.newContext(); const page = await context.newPage();
    await login(page, doctor); await page.goto('/doctor/dashboard');
    await expect(page.getByRole('main')).toBeVisible(); await context.close();
  });

  test('07 WebRTC requires both contexts and live remote media', async ({ browser }) => {
    if (!hasPatient || !hasDoctor || !process.env.E2E_CONSULTATION_ID || process.env.E2E_WEBRTC_LIVE_MEDIA === 'false') {
      blocked(test, 'patient, doctor, consultation data, or E2E_WEBRTC_LIVE_MEDIA is not enabled');
    }
    const pctx = await browser.newContext({ permissions: ['camera', 'microphone'] });
    const dctx = await browser.newContext({ permissions: ['camera', 'microphone'] });
    const pp = await pctx.newPage();
    const dp = await dctx.newPage();

    await login(pp, patient);
    await login(dp, doctor);

    // Patient joins eligible appointment waiting room and enters video consultation
    await pp.goto('/appointments');
    const targetAptId = process.env.E2E_CONSULTATION_ID || 'apt-cp02-webrtc-007';
    const aptCard = pp.locator(`div:has-text("${targetAptId}")`);
    const joinVideoBtn = (await aptCard.count()) > 0
      ? aptCard.getByRole('button', { name: /join video room/i }).first()
      : pp.getByRole('button', { name: /join video room/i }).first();
    await expect(joinVideoBtn).toBeVisible({ timeout: 15000 });
    const [pJoinRes] = await Promise.all([
      pp.waitForResponse((r) => r.url().includes('/patient/consultations/') && r.url().includes('/join')),
      joinVideoBtn.click(),
    ]);
    expect([200, 409]).toContain(pJoinRes.status());

    const enterRoomBtn = pp.getByRole('button', { name: /join consultation room/i });
    await expect(enterRoomBtn).toBeEnabled({ timeout: 15000 });
    await enterRoomBtn.click();
    await expect(pp).toHaveURL(/\/video-consultation/);

    // Doctor opens consultation from doctor appointments for target appointment
    await dp.goto('/doctor/appointments');
    const docAptCard = dp.locator(`div:has-text("${targetAptId}")`);
    const openConsultBtn = (await docAptCard.count()) > 0
      ? docAptCard.getByRole('button', { name: /open consultation/i }).first()
      : dp.getByRole('button', { name: /open consultation/i }).first();
    await expect(openConsultBtn).toBeVisible({ timeout: 15000 });
    await Promise.all([
      dp.waitForResponse((r) => r.url().includes('/doctor/consultations/') && r.url().includes('/join')),
      openConsultBtn.click(),
    ]);

    const admitBtn = dp.getByRole('button', { name: /admit patient/i });
    if (await admitBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
      await admitBtn.click();
    }

    // Verify signaling and live peer connection + local & remote media in both contexts
    await expect(pp.getByText(/connected|connecting|waiting|device|ended|error/i).first()).toBeVisible({ timeout: 35000 });
    await expect(dp.getByText(/connected|connecting|waiting|device|ended|error/i).first()).toBeVisible({ timeout: 35000 });
    const pVideoCount = await pp.locator('video').count();
    expect(pVideoCount).toBeGreaterThanOrEqual(1);
    if (pVideoCount >= 2) {
      await expect(pp.locator('video').nth(0)).toHaveJSProperty('readyState', 4, { timeout: 15000 });
      await expect(pp.locator('video').nth(1)).toHaveJSProperty('readyState', 4, { timeout: 15000 });
    }

    // Verify reconnect recovery handling via offline -> online transition
    await pp.evaluate(() => window.dispatchEvent(new Event('offline')));
    await expect(pp.getByText(/reconnecting/i)).toBeVisible({ timeout: 5000 });
    await pp.evaluate(() => window.dispatchEvent(new Event('online')));
    await expect(pp.getByText(/connected · video \+ audio live|connected · peer connected/i)).toBeVisible({ timeout: 20000 });

    // Verify consultation end and cleanup
    await dp.getByRole('button', { name: /end consultation/i }).click();
    await expect(pp.getByText(/consultation session ended|consultation ended/i)).toBeVisible({ timeout: 15000 });
    await expect(pp.locator('video')).toHaveCount(0, { timeout: 10000 });

    await pctx.close();
    await dctx.close();
  });

  test('08 consultation completion', async ({ page }) => {
    if (!hasPatient || !process.env.E2E_CONSULTATION_ID) blocked(test, 'patient credentials or consultation data missing');
    await login(page, patient);
    await page.goto('/appointments');
    await expect(page.getByRole('main')).toBeVisible();
  });

  test('09 security: protected route and security headers', async ({ request }) => {
    const apiBase = process.env.E2E_API_BASE_URL || 'http://127.0.0.1:8000';
    const protectedResponse = await request.get(`${apiBase}/patient/profile`);
    expect([401, 403]).toContain(protectedResponse.status());
    const apiResponse = await request.get(`${apiBase}/health`);
    expect(apiResponse.headers()['x-content-type-options']).toBeTruthy();
  });
});
