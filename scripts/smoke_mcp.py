"""Exercise all eight tools on a Twiggy judge instance with a fresh test account."""

import argparse
import asyncio
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def smoke(base_url: str) -> None:
    async with httpx.AsyncClient(base_url=base_url, timeout=20) as client:
        response = await client.post("/api/eval/token", json={
            "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500,
        })
        response.raise_for_status()
        client.headers["Authorization"] = f"Bearer {response.json()['token']}"

        async with streamable_http_client(f"{base_url}/mcp", http_client=client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                async def call(name, **arguments):
                    result = await session.call_tool(name, arguments)
                    if result.is_error or not isinstance(result.structured_content, dict):
                        raise RuntimeError(f"{name} did not return a structured result")
                    return result.structured_content

                search = await call("search_restaurants", max_total=500, include_matching_dishes=True)
                restaurant = next(row for row in search["restaurants"] if row["matching_dishes"])
                dish = restaurant["matching_dishes"][0]
                menu = await call("get_menu", restaurant_id=restaurant["id"], query=dish["name"])
                assert any(row["id"] == dish["dish_id"] for row in menu["dishes"])

                add = await call("add_to_cart", dish_id=dish["dish_id"], quantity=1)
                cart = await call("view_cart")
                assert add["ok"] and cart["cart"]["items"]
                assert not (await call("place_order", confirmation_id=str(uuid4())))["ok"]

                preview = await call("preview_order")
                assert preview["ok"] and preview["confirmation_id"]
                placement = await call("place_order", confirmation_id=preview["confirmation_id"])
                assert placement["ok"], placement.get("error")
                order_id = placement["order"]["id"]
                assert (await call("track_order", order_id=order_id))["order"]["id"] == order_id
                cancelled = await call("cancel_order", order_id=order_id, reason="Judge instance smoke test")
                assert cancelled["ok"], cancelled.get("error")

    print("Eval token, eight MCP tools, checkout rejection, placement, tracking and cancellation passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", help="Judge base URL without /mcp. Creates and cancels a simulated order.")
    args = parser.parse_args()
    asyncio.run(smoke(args.base_url.rstrip("/")))
