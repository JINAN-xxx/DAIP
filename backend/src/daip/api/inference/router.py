from fastapi import APIRouter

from daip.api.inference.agents import router as agents_router
from daip.api.inference.chat import router as chat_router
from daip.api.inference.embeddings import router as embeddings_router
from daip.api.inference.mcp import router as mcp_router
from daip.api.inference.models import router as models_router
from daip.api.inference.rerank import router as rerank_router
from daip.api.inference.response_api import router as response_router

router = APIRouter()
router.include_router(models_router)
router.include_router(chat_router)
router.include_router(response_router)
router.include_router(embeddings_router)
router.include_router(rerank_router)
router.include_router(agents_router)
router.include_router(mcp_router)
