"""Machining-centre programs (FANUC 0i-MF). First: drilling, tapping and reaming hole patterns."""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth.deps import any_user
from app.db.models import User
from app.gcode.drilling import MATERIALS, generate

router = APIRouter(prefix="/milling", tags=["milling"])


class DrillRequest(BaseModel):
    part_number: str = Field("", max_length=64)
    title: str = Field("", max_length=64)
    program_number: int | None = Field(None, ge=1, le=9999)
    stock: dict[str, float | None]
    origin: str = Field("corner", pattern="^(corner|centre)$")
    holes: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    settings: dict[str, Any] = Field(default_factory=dict)


@router.get("/materials")
def materials(_: User = Depends(any_user)) -> list[str]:
    return list(MATERIALS)


@router.post("/drill")
def drill_program(body: DrillRequest, _: User = Depends(any_user)) -> dict[str, Any]:
    r = generate(body.model_dump())
    return {
        "text": r.text,
        "problems": r.problems,
        "notes": r.notes,
        "operations": r.operations,
        "moves": r.moves,
    }
