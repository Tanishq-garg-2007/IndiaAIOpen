import { expect, test } from '@playwright/test';

const api = 'http://127.0.0.1:28180';

test('preview must be accepted in the browser before an order exists', async ({ page, request }) => {
  const issued = await request.post(`${api}/api/eval/token`, {
    data: { diet: 'veg', allergens: ['peanut'], city: 'Bengaluru', budget: 500 },
  });
  expect(issued.ok()).toBeTruthy();
  const { token } = await issued.json();
  const headers = { Authorization: `Bearer ${token}` };
  const search = await request.get(`${api}/api/restaurants?diet=veg&max_total=350&limit=12`, { headers });
  expect(search.ok()).toBeTruthy();
  const catalog = await search.json();
  const dish = catalog.restaurants.flatMap((restaurant: { matching_dishes: { dish_id: string }[] }) =>
    restaurant.matching_dishes)[0];
  expect(dish).toBeDefined();
  const added = await request.post(`${api}/api/cart/items`, {
    headers, data: { dish_id: dish.dish_id, quantity: 1 },
  });
  expect((await added.json()).ok).toBe(true);

  await page.addInitScript((value) => localStorage.setItem('twiggy_token', value), token);
  await page.goto('/');
  await page.getByRole('button', { name: 'Preview Order', exact: true }).click();
  const confirm = page.getByRole('button', { name: 'Confirm & Place Order' });
  await expect(confirm).toBeEnabled();
  expect(await (await request.get(`${api}/api/orders`, { headers })).json()).toEqual([]);
  const trackingRequest = page.waitForRequest((incoming) => new URL(incoming.url()).pathname.endsWith('/stream')
    && new URL(incoming.url()).pathname.startsWith('/api/orders/'));
  await confirm.click();
  await expect(page.getByText(/Order confirmed from/)).toBeVisible();
  const tracking = await trackingRequest;
  expect(new URL(tracking.url()).search).toBe('');
  expect((await tracking.allHeaders()).authorization).toBe(`Bearer ${token}`);
  await expect(page.getByText('DELIVERED', { exact: true })).toBeVisible();
  expect(await (await request.get(`${api}/api/orders`, { headers })).json()).toHaveLength(1);
});
