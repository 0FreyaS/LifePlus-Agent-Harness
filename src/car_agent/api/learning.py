"""Controls for the current owner's local candidate learning journal."""
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

Mode = Literal["demo", "live"]
Domain = Literal["music", "navigation", "local_life"]


class OptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class Rollback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt = Field(gt=0)


def learning_router(user_id) -> APIRouter:
    router = APIRouter(prefix="/api/learning", tags=["learning"])

    def current_owner(request: Request, x_demo_user: str | None = Header(default=None)):
        return user_id(request, x_demo_user)

    @router.get("/{mode}")
    async def summary(mode: Mode, request: Request, owner: str = Depends(current_owner)):
        return await request.app.state.learning.summary(owner, mode)

    @router.put("/{mode}")
    async def configure(mode: Mode, payload: OptIn, request: Request, owner: str = Depends(current_owner)):
        await request.app.state.learning.configure(owner, mode, payload.enabled)
        return await request.app.state.learning.summary(owner, mode)

    @router.delete("/{mode}")
    async def clear(mode: Mode, request: Request, owner: str = Depends(current_owner)):
        await request.app.state.learning.clear(owner, mode)
        return await request.app.state.learning.summary(owner, mode)

    @router.post("/{mode}/{domain}/rollback")
    async def rollback(mode: Mode, domain: Domain, payload: Rollback, request: Request,
                       owner: str = Depends(current_owner)):
        if not await request.app.state.learning.rollback(owner, mode, domain, payload.version):
            raise HTTPException(409, "当前策略已变化，请刷新后重试。")
        return await request.app.state.learning.summary(owner, mode)

    return router
