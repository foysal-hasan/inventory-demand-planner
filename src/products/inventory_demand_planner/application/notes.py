"""Optional: Claude writes a buying note from the open problems. The job removes sentences that fail the check."""

from __future__ import annotations

from uuid import UUID

from foundation.application.ports import LanguageModel
from foundation.domain.errors import Conflict, LimitReached, NotFound, Unavailable
from products.inventory_demand_planner.domain.exceptions import LABELS
from products.inventory_demand_planner.domain.note import (
    INSTRUCTIONS,
    MAX_FACTS,
    Fact,
    Note,
    build_prompt,
    describe_orders,
    verify,
)

from .ports import NoteStatus, OpenProblem, PlannerUnits, StoredNote
from .shop import purchase_plan

PRODUCT = "inventory-demand-planner"
NOTE_JOB = "inventory.note"


class Notes:
    def __init__(self, units: PlannerUnits, model: LanguageModel):
        self._units, self._model = units, model

    async def request(self, org_id: UUID, actor: str) -> StoredNote:
        async with self._units(org_id) as unit:
            shop = await unit.store.shop()
            if shop is None or shop.last_day is None:
                raise Conflict("Add your shop data first.")
            if shop.planning:
                raise Conflict("The plan is being calculated. Ask for a note when it is done.")
            note_id = await unit.store.add_note(actor)
            if note_id is None:
                raise Conflict("A note is already being written.")
            await unit.jobs.add(NOTE_JOB, {"note_id": str(note_id)}, org_id)
        return await self.get(org_id, note_id)

    async def get(self, org_id: UUID, note_id: UUID) -> StoredNote:
        async with self._units(org_id) as unit:
            note = await unit.store.note(note_id)
        if note is None:
            raise NotFound("There is no such note.")
        return note

    async def list(self, org_id: UUID, before: UUID | None, limit: int) -> list[StoredNote]:
        async with self._units(org_id) as unit:
            return await unit.store.notes(before, limit)

    async def write(self, org_id: UUID, note_id: UUID) -> None:
        async with self._units(org_id) as unit:
            note, shop, plan = await unit.store.note(note_id), await unit.store.shop(), await unit.store.plan()
            if note is None or note.status is not NoteStatus.WORKING or shop is None:
                return
            facts = [_fact(p) for p in await unit.store.problems(limit=MAX_FACTS)]
            orders = describe_orders((await purchase_plan(unit.store, shop.settings)).orders)
        try:
            answer = await self._model.structured(
                org_id=org_id, plan=plan, product=PRODUCT, system=INSTRUCTIONS, prompt=build_prompt(facts, orders),
                schema=Note,
            )
        except (LimitReached, Unavailable) as e:
            await self._fail(org_id, note_id, e.message)
            return
        kept, removed = verify(answer, facts, orders)
        async with self._units(org_id) as unit:
            await unit.store.finish_note(note_id, NoteStatus.READY, kept, removed)

    async def give_up(self, org_id: UUID, note_id: UUID) -> None:
        await self._fail(org_id, note_id, "The app failed while writing this note.")

    async def _fail(self, org_id: UUID, note_id: UUID, error: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.finish_note(note_id, NoteStatus.FAILED, error=error)


def _fact(open_problem: OpenProblem) -> Fact:
    p = open_problem.problem
    return Fact(open_problem.sku, open_problem.name, LABELS[p.code], p.level.value, p.why, p.action)
