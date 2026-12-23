"""Mount the commerce REST and SSE endpoint groups."""

from fastapi import APIRouter

from app.commerce import cart_routes, catalog_routes, group_routes, order_routes

router = APIRouter(prefix="/api", tags=["commerce"])
router.include_router(catalog_routes.router)
router.include_router(cart_routes.router)
router.include_router(order_routes.router)
router.include_router(group_routes.router)
