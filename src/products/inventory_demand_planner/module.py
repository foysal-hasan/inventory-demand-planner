"""Connects the planner's parts and hands them to the service."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import build_router
from .application.importing import IMPORT_JOB, Importing
from .application.notes import NOTE_JOB, PRODUCT, Notes
from .application.planning import PLAN_JOB, Planning
from .application.ports import Upload
from .application.shop import ShopDesk
from .infrastructure.store import PostgresPlannerUnits

DATA = Path(__file__).parent / "data"


def load_sample() -> Upload:
    files = {name: (DATA / f"{name}.csv").read_text(encoding="utf-8") for name in ("items", "suppliers", "sales")}
    return Upload(replace=True, **files)


def create(services: Services) -> ProductModule:
    units = PostgresPlannerUnits(services.database)
    importing, planning, notes = Importing(units), Planning(units), Notes(units, services.model)

    async def import_files(job: Job) -> None:
        await importing.run(_org(job), job.payload["run"])

    async def import_failed(job: Job) -> None:
        await importing.fail(_org(job), job.payload["run"])

    async def plan(job: Job) -> None:
        await planning.run(_org(job))

    async def plan_failed(job: Job) -> None:
        await planning.give_up(_org(job))

    async def write_note(job: Job) -> None:
        await notes.write(_org(job), UUID(job.payload["note_id"]))

    async def note_failed(job: Job) -> None:
        await notes.give_up(_org(job), UUID(job.payload["note_id"]))

    return ProductModule(
        slug=PRODUCT,
        name="Inventory demand planner",
        summary="Forecast demand for each product and see what to order, how much and why.",
        router=build_router(importing, planning, ShopDesk(units), notes, load_sample()),
        jobs={IMPORT_JOB: import_files, PLAN_JOB: plan, NOTE_JOB: write_note},
        failed_jobs={IMPORT_JOB: import_failed, PLAN_JOB: plan_failed, NOTE_JOB: note_failed},
    )


def _org(job: Job) -> UUID:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id
