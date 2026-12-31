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


class PlannerMode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["off", "shadow", "assist"]


def learning_router(user_id) -> APIRouter:
    router = APIRouter(prefix="/api/learning", tags=["learning"])

    def current_owner(request: Request, x_demo_user: str | None = Header(default=None)):
        return user_id(request, x_demo_user)

    @router.get("/planner/state")
    async def planner_state(request: Request, owner: str = Depends(current_owner)):
        return await request.app.state.planner_learning.summary(owner)

    @router.get("/planner/replay")
    def replay(counterexample: bool = True, owner: str = Depends(current_owner)):
        """A fixed synthetic replay. Neither reads nor trains a user's policy."""
        from ..learning.replay import experiment

        return experiment(counterexample=counterexample)

    @router.put("/planner/state")
    async def planner_configure(payload: PlannerMode, request: Request, owner: str = Depends(current_owner)):
        learner = request.app.state.planner_learning
        await learner.configure(owner, payload.state)
        return await learner.summary(owner)

    @router.delete("/planner/state")
    async def planner_clear(request: Request, owner: str = Depends(current_owner)):
        learner = request.app.state.planner_learning
        await learner.clear(owner)
        return await learner.summary(owner)

    @router.post("/planner/rollback")
    async def planner_rollback(payload: Rollback, request: Request, owner: str = Depends(current_owner)):
        learner = request.app.state.planner_learning
        if not await learner.rollback(owner, payload.version):
            raise HTTPException(409, "修复策略已更新，请刷新后再回退。")
        return await learner.summary(owner)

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
