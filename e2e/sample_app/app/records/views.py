"""Pages that work normally, and fail as the request's case says if it names one (records/cases.py)."""

import importlib.util

from billing import services
from celery import current_app
from django.core.exceptions import BadRequest
from django.http import Http404, HttpRequest, HttpResponse

from records import cases, faults, imports, lookup, models, plants, tasks

SCRATCH_FILE = "/home/jane.testpatient/scratch/patch.py"


def invoice(request: HttpRequest, id: int) -> HttpResponse:
    if request.case:
        services.total(cases.error(request.case["exception"]))
    return HttpResponse("ok")


def patients(request: HttpRequest) -> HttpResponse:
    if request.case:
        source = cases.source_file(request.case)
        if source == "records/lookup.py":
            lookup.find(cases.error(request.case["exception"]))
        if source == SCRATCH_FILE:
            _apply_scratch_patch(cases.error(request.case["exception"]))
        _fail(request)
    return HttpResponse("ok")


def new_patient(request: HttpRequest) -> HttpResponse:
    if request.case:
        if cases.source_file(request.case) == "records/models.py":
            models.save(cases.error(request.case["exception"]))
        _fail(request)
    return HttpResponse("ok")


def patient(request: HttpRequest, name: str) -> HttpResponse:
    if request.case:
        _fail(request)
    return HttpResponse("ok")


def import_file(request: HttpRequest) -> HttpResponse:
    if request.case:
        # Not JSON, so the standard library raises the case's error itself.
        imports.parse(request.case["exception"]["args"][0])
    return HttpResponse("ok")


def nightly_import(request: HttpRequest) -> HttpResponse:
    if request.case:
        imports.run_nightly(request.case)
    return HttpResponse("ok")


def queue_task(request: HttpRequest) -> HttpResponse:
    """Hands the case to the worker, its fake PHI in the task's arguments as in any Celery app."""
    if request.case and "celery" in request.case:
        task = request.case["celery"]
        current_app.send_task(task["task"], args=task["args"], kwargs=task["kwargs"])
    elif request.case:
        tasks.nightly_import.delay(request.case)
    return HttpResponse("ok")


def queue_failing_task(request: HttpRequest, name: str) -> HttpResponse:
    if name not in tasks.FAILING:
        raise Http404
    tasks.FAILING[name].delay()
    return HttpResponse("ok")


def fault(request: HttpRequest, kind: str) -> HttpResponse:
    if kind not in faults.BY_NAME:
        raise Http404
    faults.BY_NAME[kind]()
    return HttpResponse("ok")


def plant(request: HttpRequest, service: str) -> HttpResponse:
    """Logs the posted text through the catcher's logger, here or in the worker."""
    log = {"sample-web": plants.log_through_catcher, "sample-worker": tasks.log_planted.delay}.get(service)
    if log is None:
        raise Http404
    log(request.POST["message"], request.POST["exception"])
    return HttpResponse("ok")


def _fail(request: HttpRequest) -> None:
    """Fails here, with the case's local variables really in this frame and its user's details
    really on the request. Without those details the answer is 400, not the case's error."""
    simulate = request.case
    if not cases.has_its_user(request, simulate):
        raise BadRequest
    values = simulate.get("locals", {})
    patient_name, dob = values.get("patient_name"), values.get("dob")  # noqa: F841 - only to be in the frame
    raise cases.error(simulate["exception"])


def _apply_scratch_patch(error: BaseException) -> None:
    spec = importlib.util.spec_from_file_location("patch", SCRATCH_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.apply(error)
