"""Research endpoints for isolated synthetic civil coexistence studies."""

from fastapi import APIRouter, HTTPException

from app.models.coexistence import CoexistenceDraftRequest, CoexistenceScenario, StudyCase
from app.services.coexistence import reference_scenario, run_study
from app.services.coexistence_workflow import configure_study
from app.services.multiband_study import MultiBandStudy, bundle, demo_study


router = APIRouter(prefix="/api/v1/research/coexistence", tags=["civil-coexistence"])
v2_router = APIRouter(prefix="/api/v2/research/coexistence", tags=["civil-coexistence"])


@v2_router.get("/reference")
def multiband_reference() -> MultiBandStudy:
    return demo_study()


@v2_router.post("/simulate")
def multiband_simulate(study: MultiBandStudy) -> dict:
    # Bound synchronous work for the HTTP endpoint. Larger runs use the offline script.
    config = study.scenario
    tx_parts = sum(max(len(e.segments), 3) + 2 for e in config.emissions)
    rx_parts = {r.receiver_id: len(r.response or ()) + 3 for r in config.receivers}
    work = sum(tx_parts + len(config.emissions) * rx_parts[t.receiver_id] for t in config.tasks)
    if study.steps * (work + len(study.satellites)) > 200_000:
        raise HTTPException(422, "Study exceeds interactive limit. Use scripts.run_multiband_study offline.")
    try:
        return bundle(study)
    except (ValueError, ArithmeticError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/reference/{case}")
def get_reference(case: StudyCase):
    return reference_scenario(case)


@router.post("/simulate")
def simulate(scenario: CoexistenceScenario):
    return run_study(scenario)


@router.post("/draft")
def draft(request: CoexistenceDraftRequest):
    return configure_study(request)
