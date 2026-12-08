"""Research endpoints for isolated synthetic civil coexistence studies."""

from fastapi import APIRouter, HTTPException

from app.models.coexistence import CoexistenceDraftRequest, CoexistenceScenario, StudyCase
from app.services.coexistence import reference_scenario, run_study
from app.services.coexistence_workflow import configure_study


router = APIRouter(prefix="/api/v1/research/coexistence", tags=["civil-coexistence"])


@router.get("/reference/{case}")
def get_reference(case: StudyCase):
    return reference_scenario(case)


@router.post("/simulate")
def simulate(scenario: CoexistenceScenario):
    return run_study(scenario)


@router.post("/draft")
def draft(request: CoexistenceDraftRequest):
    return configure_study(request)
