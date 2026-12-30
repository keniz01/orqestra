import { test, expect } from '@playwright/test';

test('homepage loads in Chrome', async ({ page }) => {
  await page.goto('/');
  await expect(page).toHaveTitle(/Orqestra/);
});
