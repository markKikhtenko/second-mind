from typing import Literal

from pydantic import BaseModel, Field


class Options(BaseModel):
    learning: bool
    telegram_id: str | None = None


class Entry(BaseModel):
    entry_id: str | None = None
    category: str
    kind: str
    value: str = Field(min_length=1, max_length=500)
    confirm: Literal[True]


class Rating(BaseModel):
    rating: Literal[-1, 1]


class Reset(BaseModel):
    confirm: Literal[True]


def register_profile(router, profile):
    @router.get("/profile")
    async def overview():
        return await profile.overview()

    @router.put("/profile/settings")
    async def configure(value: Options):
        await profile.configure(value.learning, value.telegram_id)
        return await profile.state()

    @router.put("/profile/entries")
    async def upsert(value: Entry):
        return await profile.save(**value.model_dump())

    @router.get("/profile/entries/{key}/source")
    async def source(key: str):
        row = await profile.db.fetch_one(
            """SELECT m.content,m.created_at,m.transport FROM profile_entries p
            JOIN messages m ON m.id=p.message_id WHERE p.id=?""",
            (key,),
        )
        if not row:
            raise ValueError("Исходное сообщение недоступно")
        return row

    @router.delete("/profile/entries/{key}")
    async def remove(key: str):
        await profile.delete(key)
        return {"deleted": True}

    @router.post("/profile/reset")
    async def clear(value: Reset):
        await profile.reset()
        return {"reset": True}

    @router.put("/profile/feedback/{run_id}")
    async def rate(run_id: str, value: Rating):
        await profile.feedback(run_id, value.rating)
        return {"saved": True}
