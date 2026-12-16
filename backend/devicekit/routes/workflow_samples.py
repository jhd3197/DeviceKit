"""Workspace-scoped sample runs and immutable, named regression cases."""
import uuid

from flask import jsonify, request
from sqlalchemy.exc import IntegrityError

from devicekit.db import session_scope
from devicekit.models.automation import Automation, WorkflowSample
from devicekit.services.scopes import require_scope
from devicekit.workflow.simulation import MAX_REQUEST_BYTES, expectations, simulate_isolated


def _expected(report):
    return expectations(report)["local"]


def _compare(report, expected):
    actual = _expected(report)
    nodes = actual["nodes"].keys() | expected["nodes"].keys()
    changed = sorted(n for n in nodes if actual["nodes"].get(n) != expected["nodes"].get(n))
    return {"matches": actual == expected, "changed_nodes": changed, "expected_status": expected["status"]}


class SampleRequestError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def register(bp, client, workspace):
    @bp.errorhandler(SampleRequestError)
    def invalid(exc):
        return jsonify(error=str(exc)), exc.status

    def body():
        if (request.content_length or 0) > MAX_REQUEST_BYTES:
            raise SampleRequestError("Use a smaller graph or sample.", 413)
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise SampleRequestError("Expected a JSON simulation request.")
        return data

    def workflow(automation_id):
        saved = client.get_automation(automation_id)
        if not saved or saved.get("workspace_id") != workspace():
            raise SampleRequestError("Unknown workflow", 404)
        return saved

    def run(data, saved=None):
        if saved and not {"graph", "steps"}.intersection(data):
            if saved.get("graph") is not None:
                data["graph"] = saved["graph"]
            else:
                data["steps"] = saved.get("steps") or []
        try:
            return simulate_isolated(data)
        except (ValueError, RecursionError) as exc:
            raise SampleRequestError(str(exc)) from exc

    def cases(session, automation_id):
        return (session.query(WorkflowSample).join(Automation)
                .filter(WorkflowSample.automation_id == automation_id, Automation.workspace_id == workspace()))

    def get_case(session, automation_id, sample_id):
        if not isinstance(sample_id, str):
            raise SampleRequestError("Choose a saved test case.")
        row = cases(session, automation_id).filter(WorkflowSample.id == sample_id).one_or_none()
        if row is None:
            raise SampleRequestError("Unknown test case", 404)
        return row

    @bp.post('/automations/simulate')
    @bp.post('/automations/<automation_id>/simulate')
    @require_scope('automations:write')
    def simulate_workflow(automation_id=None):
        data = body()
        saved = workflow(automation_id) if automation_id else None
        expected = None
        focus = data.get("through_node")
        if focus is not None and not isinstance(focus, str):
            raise SampleRequestError("Choose one step from a saved whole-workflow case.")
        if "case_id" in data:
            with session_scope() as s:
                case = get_case(s, automation_id, data["case_id"])
                expected = case.expected
                # Direct API callers may replay using just the case ID. Editors supply
                # all three fields when testing a modified copy of the case.
                data = {**case.scenario, **data}
                if focus is not None and (case.scenario.get("node_id") or focus not in expected["nodes"]):
                    raise SampleRequestError("Choose a step covered by a saved whole-workflow case.")
        elif focus is not None:
            raise SampleRequestError("Choose a saved case to supply the earlier sample results.")
        report = run(data, saved)
        if focus is not None:
            actual = _expected(report)["nodes"].get(focus)
            matches = report["status"] != "blocked" and actual == expected["nodes"][focus]
            report["comparison"] = {"scope":"step","matches":matches,"changed_nodes":[] if matches else [focus]}
        elif expected:
            report["comparison"] = _compare(report, expected)
        return jsonify(report)

    @bp.route('/automations/<automation_id>/samples', methods=["GET", "POST"])
    @require_scope('automations:write')
    def workflow_cases(automation_id):
        saved = workflow(automation_id)
        if request.method == "GET":
            with session_scope() as s:
                rows = cases(s, automation_id).with_entities(WorkflowSample.id, WorkflowSample.name)
                return jsonify(cases=[dict(row._mapping) for row in rows.order_by(WorkflowSample.name)])
        data = body()
        if data.get("through_node") is not None:
            raise SampleRequestError("Save the whole workflow or an independent single-step test case.")
        name = data.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise SampleRequestError("Enter a test case name of up to 80 characters.")
        report = run(data, saved)
        if report["status"] == "blocked":
            raise SampleRequestError("Complete the sample test before saving its expected results.")
        scenario = {k: data[k] for k in ("node_id", "trigger", "samples") if k in data}
        new_id = str(uuid.uuid4())
        try:
            with session_scope() as s:
                if not s.query(Automation.id).filter_by(id=automation_id, workspace_id=workspace()).first():
                    raise SampleRequestError("Unknown workflow", 404)
                s.add(WorkflowSample(id=new_id, automation_id=automation_id, name=name.strip(),
                                     scenario=scenario, expected=_expected(report)))
        except IntegrityError as exc:
            raise SampleRequestError("The workflow changed or the test case name is already in use.", 409) from exc
        return jsonify(id=new_id, name=name.strip()), 201

    @bp.route('/automations/<automation_id>/samples/<sample_id>', methods=["GET", "DELETE"])
    @require_scope('automations:write')
    def workflow_case(automation_id, sample_id):
        with session_scope() as s:
            case = get_case(s, automation_id, sample_id)
            if request.method == "DELETE":
                s.delete(case)
                return "", 204
            return jsonify(id=case.id, name=case.name, scenario=case.scenario)
