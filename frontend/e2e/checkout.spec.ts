import { expect, test, type APIRequestContext } from '@playwright/test';

const api = `http://127.0.0.1:${Number(process.env.TWIGGY_TEST_API_PORT ?? 28180)}`;

async function seedCart(request: APIRequestContext) {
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
  return { token, headers, dishId: dish.dish_id };
}

test('preview must be accepted in the browser before an order exists', async ({ page, request }) => {
  const { token, headers } = await seedCart(request);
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
  await page.getByRole('button', { name: 'Order History', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Order history' })).toBeVisible();
  await expect(page.getByRole('article')).toHaveCount(1);
});

test('saved-city menu shares the agent cart and manual checkout appears in order history', async ({ page, request }) => {
  const issued = await request.post(`${api}/api/eval/token`, {
    data: { diet: 'veg', city: 'Pune', budget: 800 },
  });
  expect(issued.ok()).toBeTruthy();
  const { token } = await issued.json();
  const headers = { Authorization: `Bearer ${token}` };
  const response = await request.get(`${api}/api/restaurants?city=Pune&only_open=true&limit=50`, { headers });
  expect(response.ok()).toBeTruthy();
  const { restaurants } = await response.json() as { restaurants: { id: string; name: string }[] };
  const restaurant = restaurants[0];
  const menuResponse = await request.get(`${api}/api/restaurants/${restaurant.id}/menu?limit=50`, { headers });
  expect(menuResponse.ok()).toBeTruthy();
  const { dishes } = await menuResponse.json() as {
    dishes: { id: string; name: string; price: number; in_stock: boolean; is_veg: boolean; contains_egg: boolean }[];
  };
  const dish = dishes.find((entry) => entry.in_stock && entry.is_veg && !entry.contains_egg && entry.price < 1000
    && dishes.filter((match) => match.name === entry.name).length === 1);
  if (!dish) throw new Error('Test restaurant needs a uniquely named vegetarian dish');

  await page.addInitScript((value) => localStorage.setItem('twiggy_token', value), token);
  await page.goto('/');
  const navigation = page.getByRole('navigation', { name: 'Shopping modes' });
  const cityRequest = page.waitForRequest((incoming) => {
    const url = new URL(incoming.url());
    return url.pathname === '/api/restaurants' && url.searchParams.get('city') === 'Pune';
  });
  await navigation.getByRole('button', { name: 'Menu', exact: true }).click();
  await cityRequest;
  const menu = page.getByRole('region', { name: 'Restaurants near you' });
  await menu.getByRole('button', { name: new RegExp(restaurant.name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')) }).click();
  await expect(page.getByRole('heading', { name: restaurant.name, exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: /^Add / })).toHaveCount(dishes.length);
  const item = page.getByRole('listitem').filter({ has: page.getByRole('button', { name: `Add ${dish.name}`, exact: true }) });
  await expect(item.getByText(`₹${dish.price.toFixed(2)}`, { exact: true })).toBeVisible();
  await item.getByRole('button', { name: `Add ${dish.name}`, exact: true }).click();
  await expect(page.locator('aside').getByText(dish.name, { exact: true })).toBeVisible();

  await navigation.getByRole('button', { name: 'Agent', exact: true }).click();
  await expect(page.getByPlaceholder(/Ask Genie/)).toBeVisible();
  await expect(page.locator('aside').getByText(dish.name, { exact: true })).toBeVisible();
  await navigation.getByRole('button', { name: 'Menu', exact: true }).click();
  await page.getByRole('button', { name: 'Preview Order', exact: true }).click();
  const review = page.getByRole('dialog', { name: 'Review your order' });
  await expect(review).toBeVisible();
  expect(await (await request.get(`${api}/api/orders`, { headers })).json()).toEqual([]);
  await review.getByRole('button', { name: 'Place order', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Order history' })).toBeVisible();
  const order = page.getByRole('article').filter({ has: page.getByRole('heading', { name: restaurant.name }) });
  await expect(order.getByText(`1 × ${dish.name}`, { exact: true })).toBeVisible();
  const persisted = await (await request.get(`${api}/api/orders?limit=1`, { headers })).json();
  expect(persisted).toHaveLength(1);
  expect(persisted[0].items[0].dish_id).toBe(dish.id);
  expect(await (await request.get(`${api}/api/orders?limit=1&offset=1`, { headers })).json()).toEqual([]);
});

test('chat doubling, removing and undoing update the visible cart in one session', async ({ page, request }) => {
  const { token, headers, dishId } = await seedCart(request);
  await page.addInitScript((value) => localStorage.setItem('twiggy_token', value), token);
  await page.goto('/');

  const input = page.getByPlaceholder(/Ask Genie/);
  const sidebar = page.locator('aside');
  await input.fill('double it');
  await input.press('Enter');
  await expect(page.getByText(/is now 2/)).toBeVisible();
  await expect(input).toBeEnabled();

  await input.fill('remove it');
  await input.press('Enter');
  await expect(sidebar.getByText('Nothing in your cart yet')).toBeVisible();
  await expect(input).toBeEnabled();

  await input.fill('undo');
  await input.press('Enter');
  await expect(page.getByText(/I undid the last cart change/)).toBeVisible();
  await expect(sidebar.getByRole('button', { name: 'Preview Order' })).toBeVisible();
  const { cart } = await (await request.get(`${api}/api/cart`, { headers })).json();
  expect(cart.items).toEqual([expect.objectContaining({ dish_id: dishId, quantity: 2 })]);
  expect(await (await request.get(`${api}/api/orders`, { headers })).json()).toEqual([]);
});
