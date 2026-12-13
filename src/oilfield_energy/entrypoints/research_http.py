"""HTTP surface for offline research cases, isolated from fixed-example contracts."""

from collections.abc import Callable
from datetime import datetime
from typing import Literal, ParamSpec, Protocol, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from oilfield_energy.workflows.research_case.contracts import (
    CaseCatalog,
    CaseName,
    ClusterCaseSelection,
    ClusterSelection,
    EditorCaseCatalog,
    Inspection,
    NetworkCaseEntry,
    NetworkResearchCase,
    OpenedResearchCase,
    RegionCatalog,
    ResearchCase,
    ResearchCaseConflict,
    ResearchQueueFull,
    ResearchStorageFull,
    SavedCase,
    TariffPreview,
)
from oilfield_energy.workflows.research_case.contracts_cluster_fleet import FrozenClusterFleetRun
from oilfield_energy.workflows.research_case.contracts_hour import (
    FrozenFleetRun,
    HourCaseOption,
    HourRunInput,
    HourRunSelection,
    HourStudyResult,
)

_Params = ParamSpec("_Params")
_Return = TypeVar("_Return")


class ResearchService(Protocol):
    def cases(self, cluster: bool | None, *, local_editor: bool = False) -> dict[str, object]: ...
    def case(self, case_id: str, *, local_editor: bool = False) -> dict[str, object]: ...
    def open_editor_case(
        self, case_id: str, revision: str | None, *, local_editor: bool = False
    ) -> OpenedResearchCase: ...
    def update_case(
        self, case_id: str, expected: str, raw: bytes, *, local_editor: bool = False
    ) -> OpenedResearchCase: ...
    def hour_study(self, case_id: str) -> dict[str, object] | None: ...
    def hour_case_options(self) -> list[HourCaseOption]: ...
    def submit_hour_case(self, case_id: str, payload: bytes) -> dict[str, object]: ...
    def hour_run_result(self, job_id: str) -> dict[str, object]: ...
    def hour_run_input(self, job_id: str) -> HourRunInput: ...
    def create_case(
        self, case_id: str, raw: bytes, composed: bool, *, local_editor: bool = False
    ) -> SavedCase | NetworkCaseEntry: ...
    def copy_name(self, title: str) -> dict[str, object]: ...
    def submit_case(
        self, case_id: str, raw: bytes, *, local_editor: bool = False
    ) -> dict[str, object]: ...
    def single_initial_preview(
        self, case_id: str, revision: str, raw: bytes, *, local_editor: bool = False
    ) -> BaseModel: ...
    def region_versions(self) -> dict[str, object]: ...
    def case_versions(self, cluster: bool | None) -> dict[str, object]: ...
    def compose_cases(self, raw: bytes, *, local_editor: bool = False) -> NetworkResearchCase: ...
    def compose(self, raw: bytes) -> ResearchCase: ...
    def inspect_selection(self, raw: bytes, period: int, publish: bool) -> dict[str, object]: ...
    def history(self, *, local_editor: bool = False) -> list[dict[str, object]]: ...
    def template(self, region: str, cluster: bool) -> dict[str, object]: ...
    def default_tariff(self, start: datetime, periods: int) -> TariffPreview: ...
    def version(self, digest: str) -> dict[str, object]: ...
    def inspect(
        self, raw: bytes, period: int, publish: bool, expected_revision: str | None = None
    ) -> dict[str, object]: ...
    def submit(self, raw: bytes) -> dict[str, object]: ...
    def record(self, job_id: str, *, local_editor: bool = False) -> dict[str, object]: ...


async def payload(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 2 * 1024 * 1024:
            raise HTTPException(413, "研发输入上限为 2 MiB")
        data.extend(chunk)
    return bytes(data)


def local_editor(request: HTTPConnection) -> bool:
    local = {"127.0.0.1", "::1", "localhost"}
    origin = request.headers.get("origin")
    return bool(
        request.client
        and request.client.host in local
        and request.url.hostname in local
        and not any(
            key in request.headers for key in ("forwarded", "x-forwarded-for", "x-forwarded-host")
        )
        and (
            origin is None
            or origin
            in {"http://127.0.0.1:3000", "http://localhost:3000", str(request.base_url).rstrip("/")}
        )
    )


def editor_response(
    request: Request, data: object, private: bool, *, status_code: int = 200
) -> JSONResponse:
    if private and local_editor(request):
        request.scope["local_research_case"] = True
        return JSONResponse(
            data,
            status_code=status_code,
            headers={"Cache-Control": "private, no-store", "Vary": "Origin"},
        )
    return JSONResponse(data, status_code=status_code)


def research_router(
    get_service: Callable[[Request], ResearchService],
    submission: type[BaseModel],
    case_run_options: type[BaseModel],
    frozen_run: type[BaseModel],
    job_status: type[BaseModel],
    initial_preview: type[BaseModel],
) -> APIRouter:
    router = APIRouter(prefix="/api/research")

    # Input bytes are size-limited and checked for duplicate keys before decoding.
    # Their nested schemas are registered by the version and frozen-run responses.
    def body_contract(model: type[BaseModel]) -> dict[str, object]:
        schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        definitions = schema.pop("$defs", {})
        if model in (submission, case_run_options):
            # FrozenRun publishes a read-only request that also explains retired events.
            executable = schema["properties"]["request"]["$ref"].rsplit("/", 1)[1]
            schema["properties"]["request"] = definitions[executable]
        return {
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": schema}},
            }
        }

    def invoke(
        fn: Callable[_Params, _Return],
        *args: _Params.args,
        **kwargs: _Params.kwargs,
    ) -> _Return:
        try:
            return fn(*args, **kwargs)
        except ResearchQueueFull as exc:
            raise HTTPException(429, str(exc)) from exc
        except ResearchStorageFull as exc:
            raise HTTPException(507, str(exc)) from exc
        except ResearchCaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValidationError as exc:
            errors = [
                ".".join(map(str, e["loc"])) + ": " + e["msg"]
                for e in exc.errors(include_input=False)[:20]
            ]
            raise HTTPException(422, "；".join(errors)) from exc
        except (ValueError, RecursionError) as exc:
            raise HTTPException(422, str(exc)) from exc
        except (KeyError, FileNotFoundError) as exc:
            raise HTTPException(404, "算例或任务不存在") from exc

    async def invoke_async(
        fn: Callable[_Params, _Return],
        *args: _Params.args,
        **kwargs: _Params.kwargs,
    ) -> _Return:
        def call() -> _Return:
            return invoke(fn, *args, **kwargs)

        return await run_in_threadpool(call)

    def cases(request: Request, cluster: bool | None = None):
        data = invoke(get_service(request).cases, cluster, local_editor=local_editor(request))
        catalog = EditorCaseCatalog.model_validate(data)
        return editor_response(
            request,
            catalog.model_dump(mode="json"),
            any(isinstance(row, NetworkCaseEntry) or row.fixed_profile for row in catalog.cases),
        )

    router.add_api_route("/cases", cases, methods=["GET"], response_model=EditorCaseCatalog)

    def copy_name(request: Request, title: str = Query(min_length=1, max_length=100)):
        return invoke(get_service(request).copy_name, title)

    router.add_api_route("/cases/copy-name", copy_name, methods=["GET"], response_model=CaseName)

    def read_case(case_id: str, request: Request):
        data = invoke(get_service(request).case, case_id, local_editor=local_editor(request))
        return editor_response(request, data, not data.get("portable"))

    router.add_api_route(
        "/cases/{case_id}", read_case, methods=["GET"], response_model=NetworkResearchCase
    )

    def read_case_draft(
        case_id: str,
        request: Request,
        revision: str | None = Query(default=None, pattern=r"^[a-f0-9]{64}$"),
    ):
        opened = invoke(
            get_service(request).open_editor_case,
            case_id,
            revision,
            local_editor=local_editor(request),
        )
        return editor_response(request, opened.model_dump(mode="json"), True)

    router.add_api_route(
        "/cases/{case_id}/draft",
        read_case_draft,
        methods=["GET"],
        response_model=OpenedResearchCase,
    )

    def hour_study(case_id: str, request: Request):
        if not local_editor(request):
            raise HTTPException(404, "算例不存在")
        data = invoke(get_service(request).hour_study, case_id)
        return editor_response(request, data, True)

    router.add_api_route(
        "/cases/{case_id}/hour-study",
        hour_study,
        methods=["GET"],
        response_model=HourStudyResult | None,
    )

    def hour_case_options(request: Request) -> list[HourCaseOption] | JSONResponse:
        if not local_editor(request):
            return []
        rows = invoke(get_service(request).hour_case_options)
        return editor_response(request, [row.model_dump(mode="json") for row in rows], True)

    router.add_api_route(
        "/hour-cases", hour_case_options, methods=["GET"], response_model=list[HourCaseOption]
    )

    async def submit_hour_case(case_id: str, request: Request):
        if not local_editor(request):
            raise HTTPException(404, "算例不存在")
        data = await invoke_async(
            get_service(request).submit_hour_case, case_id, await payload(request)
        )
        return editor_response(request, data, True, status_code=202)

    router.add_api_route(
        "/cases/{case_id}/hour-runs",
        submit_hour_case,
        methods=["POST"],
        status_code=202,
        response_model=job_status,
        openapi_extra=body_contract(HourRunSelection),
    )

    def hour_run_result(job_id: str, request: Request):
        if not local_editor(request):
            raise HTTPException(404, "任务不存在")
        try:
            data = invoke(get_service(request).hour_run_result, job_id)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return editor_response(request, data, True)

    router.add_api_route(
        "/runs/{job_id}/hour-study",
        hour_run_result,
        methods=["GET"],
        response_model=HourStudyResult,
    )

    def hour_run_input(job_id: str, request: Request):
        if not local_editor(request):
            raise HTTPException(404, "任务不存在")
        return editor_response(
            request,
            invoke(get_service(request).hour_run_input, job_id).model_dump(mode="json"),
            True,
        )

    router.add_api_route(
        "/runs/{job_id}/hour-input", hour_run_input, methods=["GET"], response_model=HourRunInput
    )

    async def create_case(case_id: str, request: Request):
        saved = await invoke_async(
            get_service(request).create_case,
            case_id,
            await payload(request),
            False,
            local_editor=local_editor(request),
        )
        return editor_response(
            request, saved.model_dump(mode="json"), isinstance(saved, NetworkCaseEntry)
        )

    router.add_api_route(
        "/cases/{case_id}",
        create_case,
        methods=["POST"],
        response_model=SavedCase | NetworkCaseEntry,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "oneOf": [
                                {"$ref": "#/components/schemas/ResearchCase"},
                                {"$ref": "#/components/schemas/NetworkResearchCase"},
                            ]
                        }
                    }
                },
            }
        },
    )

    async def update_case(
        case_id: str,
        request: Request,
        expected_revision: str = Query(pattern=r"^[a-f0-9]{64}$"),
    ):
        saved = await invoke_async(
            get_service(request).update_case,
            case_id,
            expected_revision,
            await payload(request),
            local_editor=local_editor(request),
        )
        return editor_response(request, saved.model_dump(mode="json"), True)

    router.add_api_route(
        "/cases/{case_id}",
        update_case,
        methods=["PUT"],
        response_model=OpenedResearchCase,
        openapi_extra=body_contract(NetworkResearchCase),
        responses={409: {"description": "已保存的输入版本发生变化"}},
    )

    async def create_composed_case(case_id: str, request: Request):
        saved = await invoke_async(
            get_service(request).create_case,
            case_id,
            await payload(request),
            True,
            local_editor=local_editor(request),
        )
        return editor_response(
            request, saved.model_dump(mode="json"), isinstance(saved, NetworkCaseEntry)
        )

    router.add_api_route(
        "/clusters/cases/{case_id}",
        create_composed_case,
        methods=["POST"],
        response_model=SavedCase | NetworkCaseEntry,
        openapi_extra=body_contract(ClusterSelection),
    )

    async def submit_case(case_id: str, request: Request):
        data = await invoke_async(
            get_service(request).submit_case,
            case_id,
            await payload(request),
            local_editor=local_editor(request),
        )
        return editor_response(request, data, local_editor(request), status_code=202)

    router.add_api_route(
        "/cases/{case_id}/runs",
        submit_case,
        methods=["POST"],
        status_code=202,
        response_model=job_status,
        openapi_extra=body_contract(case_run_options),
    )

    async def single_initial_preview(
        case_id: str, request: Request, revision: str = Query(pattern=r"^[a-f0-9]{64}$")
    ):
        data = await invoke_async(
            get_service(request).single_initial_preview,
            case_id,
            revision,
            await payload(request),
            local_editor=local_editor(request),
        )
        return editor_response(request, data.model_dump(mode="json"), local_editor(request))

    router.add_api_route(
        "/cases/{case_id}/initial-state",
        single_initial_preview,
        methods=["POST"],
        response_model=initial_preview,
        openapi_extra=body_contract(case_run_options),
    )

    def read_template(
        request: Request,
        region: Literal["SC", "YA_B", "YA_C"] = "SC",
        cluster: bool = False,
    ):
        return JSONResponse(get_service(request).template(region, cluster))

    router.add_api_route("/template", read_template, methods=["GET"], response_model=ResearchCase)

    def default_tariff(
        request: Request,
        start: AwareDatetime,
        periods: int = Query(ge=4, le=96),
    ) -> TariffPreview:
        return invoke(get_service(request).default_tariff, start, periods)

    router.add_api_route(
        "/tariff/default", default_tariff, methods=["GET"], response_model=TariffPreview
    )

    def version(digest: str, request: Request):
        return JSONResponse(invoke(get_service(request).version, digest))

    router.add_api_route(
        "/versions/{digest}",
        version,
        methods=["GET"],
        response_model=ResearchCase | NetworkResearchCase,
    )

    def region_versions(request: Request):
        return invoke(get_service(request).region_versions)

    router.add_api_route("/regions", region_versions, methods=["GET"], response_model=RegionCatalog)

    def editor_versions(request: Request):
        return invoke(get_service(request).case_versions, None)

    router.add_api_route(
        "/editor/versions", editor_versions, methods=["GET"], response_model=CaseCatalog
    )

    def case_versions(request: Request, cluster: bool = False):
        return invoke(get_service(request).case_versions, cluster)

    router.add_api_route("/versions", case_versions, methods=["GET"], response_model=CaseCatalog)

    async def compose_cases(request: Request):
        case = await invoke_async(
            get_service(request).compose_cases,
            await payload(request),
            local_editor=local_editor(request),
        )
        return editor_response(request, case.model_dump(mode="json"), not case.portable)

    router.add_api_route(
        "/clusters/draft",
        compose_cases,
        methods=["POST"],
        response_model=NetworkResearchCase,
        openapi_extra=body_contract(ClusterCaseSelection),
    )

    async def compose(request: Request):
        return await invoke_async(get_service(request).compose, await payload(request))

    router.add_api_route(
        "/clusters/compose",
        compose,
        methods=["POST"],
        response_model=ResearchCase,
        openapi_extra=body_contract(ClusterSelection),
    )

    async def inspect_cluster(request: Request, period: int = 0, publish: bool = False):
        return await invoke_async(
            get_service(request).inspect_selection,
            await payload(request),
            period,
            publish,
        )

    router.add_api_route(
        "/clusters/preflight",
        inspect_cluster,
        methods=["POST"],
        response_model=Inspection,
        openapi_extra=body_contract(ClusterSelection),
    )

    async def inspect(
        request: Request,
        period: int = 0,
        publish: bool = False,
        expected_revision: str | None = None,
    ):
        return await invoke_async(
            get_service(request).inspect,
            await payload(request),
            period,
            publish,
            expected_revision,
        )

    router.add_api_route(
        "/preflight",
        inspect,
        methods=["POST"],
        response_model=Inspection,
        openapi_extra=body_contract(ResearchCase),
    )

    async def submit(request: Request):
        return await invoke_async(get_service(request).submit, await payload(request))

    router.add_api_route(
        "/runs",
        submit,
        methods=["POST"],
        status_code=202,
        response_model=job_status,
        openapi_extra=body_contract(submission),
    )

    def history(request: Request):
        return get_service(request).history(local_editor=local_editor(request))

    router.add_api_route("/runs", history, methods=["GET"], response_model=list[job_status])

    def record(job_id: str, request: Request):
        data = invoke(get_service(request).record, job_id, local_editor=local_editor(request))
        return editor_response(request, data, data.get("research_version") in (3, 4))

    router.add_api_route(
        "/runs/{job_id}/input",
        record,
        methods=["GET"],
        response_model=frozen_run | FrozenFleetRun | FrozenClusterFleetRun,
    )

    return router
