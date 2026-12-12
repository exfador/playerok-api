from aiogram import Router
from .priority import router as priority_router
from .actions import router as actions_router
from .items import router as items_router
from .access import router as access_router
from .blacklist import router as blacklist_router

router = Router()
router.include_routers(priority_router, access_router, blacklist_router, items_router, actions_router)
