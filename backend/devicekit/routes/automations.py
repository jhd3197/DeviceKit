"""Automation routes (CRUD, runs, recording, schedules, AI generation)."""
import base64

from flask import Blueprint, jsonify, request, Response, g

from devicekit.services.scopes import require_scope
from devicekit.services import template_catalog
from devicekit.services import agent_screens
from devicekit.services import feed_connections, run_limits, run_reviews, shared_posts, workflow_screen


def _workspace_id():
    """The active workspace the gate attached to the principal (plan 20 part 4), or None."""
    return getattr(getattr(g, 'principal', None), 'workspace_id', None)


def make_blueprint(client, limiter):
    bp = Blueprint('automations', __name__)

    def visible(doc):
        if not doc:
            return True
        if (doc.get('template_source') or doc.get('phone_assignment') or _workspace_id() is not None or feed_connections.has_local_reference(doc)
                or feed_connections.has_local_reference(doc.get('active_revision') or {})):
            return doc.get('workspace_id') == _workspace_id()
        return True

    @bp.before_request
    def protect_bound_copy():
        args = request.view_args or {}
        id_ = args.get('automation_id')
        if args.get('run_id'):
            run = client.get_automation_run(args['run_id'])
            if not run or run.get('owner_scope') != run_reviews.owner_scope(_workspace_id()):
                return jsonify(error="Unknown run"), 404
            id_ = run.get('automation_id')
        if args.get('schedule_id'):
            id_ = (client.get_schedule(args['schedule_id']) or {}).get('automation_id')
        if request.method == 'POST' and request.path.endswith('/automations/schedules'):
            body = request.get_json(silent=True)
            id_ = body.get('automation_id') if isinstance(body, dict) else None
        if id_:
            doc = client.get_automation(id_)
            if not visible(doc):
                return jsonify(error="Unknown automation"), 404
            if doc and doc.get("workspace_id") != _workspace_id() and request.method in ("PUT", "POST"):
                data = request.get_json(silent=True)
                if isinstance(data, dict) and feed_connections.has_local_reference(data):
                    return jsonify(error="Open the workflow's workspace before binding a local resource."), 403

    def visible_records(records):
        if not records:
            return []
        hidden = {a['id'] for a in client.list_automations() if not visible(a)}
        return [x for x in records if x.get('automation_id') not in hidden]

    def editor_actions():
        from devicekit.db import session_scope
        from devicekit.models.automation import Automation, FeedConnection, LibraryItem
        types = client.get_step_types()
        from devicekit.services import app_accounts
        with session_scope() as s:
            accounts = {a["id"]: a["name"] for a in app_accounts.choices(s,run_reviews.owner_scope(_workspace_id()))}
            checks = {r.id: r.history[r.selected-1]['name'] + ' · v' + str(r.selected)
                      for r in s.query(LibraryItem).filter_by(kind='check', workspace_id=_workspace_id())}
            feeds = dict(s.query(FeedConnection.id, FeedConnection.name).filter_by(
                owner_scope=run_reviews.owner_scope(_workspace_id()), enabled=True).order_by(FeedConnection.name).all())
            reminders = dict(s.query(FeedConnection.id, FeedConnection.name).filter_by(
                owner_scope=run_reviews.owner_scope(_workspace_id()),enabled=True,kind="reader-reminders")
                .order_by(FeedConnection.name).all())
            flows = dict(s.query(Automation.id, Automation.name).filter_by(workspace_id=_workspace_id())
                         .order_by(Automation.name, Automation.id).all())
            paired = {row['id']: f"{row['device']} · user {row['android_user']}"
                      for row in agent_screens.choices(s, run_reviews.owner_scope(_workspace_id()))}
        bindings = [('screen_check', 'action_id', 'Shared check', checks),
                    (agent_screens.ACTION, 'link_id', 'Linked installation', paired),
                    ('check_agent_reader_item', 'link_id', 'Linked installation', paired),
                    ('check_agent_reader_item', 'account_id', 'Named Reader profile', accounts)]
        bindings.extend((kind, 'source_id', 'Feed connection', reminders if kind == 'collect_reader_reminders' else feeds)
                        for kind in feed_connections.ACTIONS)
        bindings.append(('propose_workflow', 'workflow_id', 'Follow-up workflow', flows))
        for kind, field, label, options in bindings:
            if kind in types:
                types[kind]['config'] = {**types[kind]['config'], field: {'label':label, 'required':True, 'type':'select',
                                                'options':['', *options], 'optionNames':{'':'Choose a value', **options}}}
        return types

    @bp.errorhandler(template_catalog.ReviewChanged)
    @bp.errorhandler(workflow_screen.AssignmentConflict)
    def changed(error):
        return jsonify(error=str(error)), 409

    @bp.get('/automations/<automation_id>/limits')
    @require_scope('automations:read')
    def automation_limits(automation_id):
        try:
            return jsonify(run_limits.configure(_workspace_id(), automation_id))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @bp.put('/automations/<automation_id>/limits')
    @require_scope('automations:write')
    def set_automation_limits(automation_id):
        try:
            return jsonify(run_limits.configure(_workspace_id(), automation_id, request.get_json(silent=True) or {}))
        except template_catalog.ReviewChanged:
            raise
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.get('/automations/action-health')
    @require_scope('automations:read')
    def action_health_get():
        """Group recent Reader and screen-check attempts by phone, app version and revision."""
        from devicekit.services.action_health import report
        try:
            return jsonify(report(_workspace_id(), request.args.get("mode", "live")))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.get('/automations/phone-operations')
    @require_scope('automations:read')
    def phone_operations_get():
        """Show the current workspace's screen owners and waiting runs."""
        from devicekit.services.phone_operations import snapshot
        return jsonify(snapshot(_workspace_id(), bool(getattr(g.principal, 'is_admin', False))))

    @bp.put('/automations/phone-operations')
    @require_scope('automations:write')
    def phone_operations_set():
        """Pause or resume new work across the host. Requires a host administrator."""
        from devicekit.services.phone_operations import ControlChanged, set_paused, snapshot
        principal = g.principal
        if not getattr(principal, 'is_admin', False):
            return jsonify(error="Host administrator access is required."), 403
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Expected a pause state and reviewed revision."), 400
        try:
            set_paused(data.get("paused"), data.get("revision"), data.get("reason", ""),
                       getattr(principal, "username", None) or principal.kind)
        except ControlChanged as exc:
            return changed(exc)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(snapshot(_workspace_id(), True))

    @bp.get('/automations/shared-posts')
    @require_scope('automations:read')
    def shared_post_list():
        try:
            return jsonify(shared_posts.listing(_workspace_id(), request.args.get('state', 'inbox'),
                                                int(request.args.get('limit', 25)), int(request.args.get('offset', 0))))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.post('/automations/shared-posts')
    @require_scope('automations:write')
    def share_post():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Expected a shared link."), 400
        try:
            item, created = shared_posts.collect(_workspace_id(), data.get('url'), data.get('topic', ''))
            return jsonify(item=item, created=created), 201 if created else 200
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.post('/automations/shared-posts/<post_id>/dismiss')
    @require_scope('automations:write')
    def dismiss_post(post_id):
        try:
            return jsonify(shared_posts.dismiss(_workspace_id(), post_id))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @bp.get('/automations/shared-posts/digest')
    @require_scope('automations:read')
    def shared_post_digest():
        return jsonify(shared_posts.digest(_workspace_id()))

    @bp.route('/automations/<automation_id>/activation', methods=['GET', 'POST'])
    @require_scope('automations:write')
    def activation_review(automation_id):
        from devicekit.services import activation
        try:
            if request.method == 'GET':
                return jsonify(activation.review(automation_id, _workspace_id()))
            data = request.get_json()
            if not isinstance(data, dict) or data.get('action') not in ('publish', 'retire'):
                return jsonify(error='Choose publish or retire.'), 400
            return jsonify(activation.publish(automation_id, _workspace_id(), data.get('fingerprint'),
                                               retire=data['action'] == 'retire'))
        except template_catalog.ReviewChanged as exc:
            return changed(exc)
        except LookupError:
            return jsonify(error='Unknown automation'), 404
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.route('/automations/library')
    @require_scope('automations:read')
    def phone_items():
        from devicekit.services.phone_library import listing
        return jsonify(listing(_workspace_id()))

    @bp.get('/automations/library/packages')
    @require_scope('automations:read')
    def local_packages():
        from devicekit.services.template_collections import listing
        return jsonify(listing(client, _workspace_id()))

    @bp.route('/automations/library/<op>', methods=['POST'])
    @require_scope('automations:write')
    @require_scope('devices:read')
    def phone_task(op):
        from devicekit.services import phone_library as library
        if op == 'import-bundle' and (request.content_length or 0) > 600 * 1024:
            return jsonify(error="Choose a template file under 512 KiB."), 413
        data = request.get_json()
        if not isinstance(data, dict):
            return jsonify(error="Expected an object."), 400
        workspace = _workspace_id()
        try:
            if op == 'import-package':
                from devicekit.services.template_collections import import_package
                return jsonify(import_package(client, workspace, data))
            if op in ('agent-screen', 'phone-setup'):
                if not getattr(g.principal, 'is_admin', False) or getattr(g.principal, 'kind', None) not in ('user', 'solo'):
                    return jsonify(error="A signed-in host administrator or the local host owner must inspect phone setup."), 403
                if op == 'agent-screen':
                    return jsonify(agent_screens.configure(client, workspace, data))
                from devicekit.services import phone_setup
                response = jsonify(phone_setup.report(client,workspace,data))
                response.headers['Cache-Control'] = 'no-store'
                return response
            if op == 'import-android-shares':
                if not getattr(g.principal, 'is_admin', False) or getattr(g.principal, 'kind', None) not in ('user', 'solo'):
                    return jsonify(error="A local administrator must review imports from the paired phone."), 403
                from devicekit.services import android_shares, source_intake
                try:
                    response = jsonify(android_shares.transfer(client, workspace, data))
                except source_intake.IntakeFull as exc:
                    return jsonify(error=str(exc)), 429
                response.headers['Cache-Control'] = 'no-store'
                return response
            if op == 'app-account':
                from devicekit.services import app_accounts
                try:
                    return jsonify(app_accounts.configure(client, workspace, data))
                except app_accounts.AccountChanged as exc:
                    return changed(exc)
            if op in ('assign-phone', 'phone-readiness'):
                return jsonify(workflow_screen.assign(client, data.get('copy'), workspace,
                                                      data.get('device'), data.get('mode'),
                                                      preview=op == 'phone-readiness',
                                                      profile_key=data.get('fingerprint'), name=data.get('name')))
            if op in ('install', 'save'):
                return jsonify(library.template(client, workspace, data, install=op == 'install'))
            if op in ('export-bundle', 'import-bundle'):
                from devicekit.services import template_bundles
                return jsonify(template_bundles.transfer(client, workspace, data, exporting=op == 'export-bundle'))
            if op == 'inspect-layout':
                from devicekit.services.screen_actions import inspect_layout
                try:
                    observation = inspect_layout(client, data.get('device'), data.get('expected_package'),
                                                 library.item_container(workspace, data))
                    report = library.describe_capture(workspace, data.get("item"), observation["screen"])
                    response = jsonify({**report, "layout": observation["layout"]})
                except workflow_screen.ScreenUnavailable as exc:
                    return changed(exc)
                response.headers['Cache-Control'] = 'no-store'
                return response
            if op in ('capture', 'record', 'select'):
                return jsonify(library.screen(client, workspace, data, op))
            if op == 'repair-reader':
                return jsonify(library.repair_reader(client, workspace, data))
            if op == 'select-action':
                return jsonify(library.select_action(workspace, data))
            if op == 'replay':
                return jsonify(library.replay(workspace, data))
            return jsonify(error='Unknown operation.'), 404
        except workflow_screen.ScreenUnavailable as exc:
            return jsonify(error=str(exc)), 409
        except (workflow_screen.AssignmentConflict, template_catalog.ReviewChanged) as exc:
            return changed(exc)
        except (TypeError, KeyError, AttributeError):
            return jsonify(error='Invalid input or unsupported workflow format.'), 400
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.route('/automations/templates')
    @require_scope('automations:read')
    def template_list():
        """Bundled templates, including setup fields and default workflows."""
        return jsonify(templates=[dict(entry, slug=slug)
                                  for slug, entry in template_catalog.catalog().items()])

    @bp.route('/automations/templates/<slug>/preview', methods=['POST'])
    @bp.route('/automations/templates/<slug>/install', methods=['POST'])
    @require_scope('automations:write')
    def template_setup(slug):
        """Review or install a manual copy. Installation requires a preview fingerprint."""
        entry = template_catalog.catalog().get(slug)
        if not entry:
            return jsonify(error='Unknown template'), 404
        installing = request.path.endswith('/install')
        allowed = {'inputs', 'fingerprint'} if installing else {'inputs'}
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data.keys() - allowed:
            return jsonify(error='Invalid template options'), 400
        args = (client, slug, entry, data.get('inputs', {}))
        try:
            if installing:
                result, code = template_catalog.install(*args, data.get('fingerprint'), _workspace_id())
                return jsonify(result), code
            return jsonify(template_catalog.preview(*args, workspace_id=_workspace_id()))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.route('/automations/step-types')
    @require_scope('automations:read')
    def automation_step_types():
        return jsonify(editor_actions())

    @bp.route('/automations')
    @require_scope('automations:read')
    def automations_list():
        # Narrowed to the active workspace when one is set; otherwise unchanged (all automations).
        automations = [a for a in client.list_automations(workspace_id=_workspace_id()) if visible(a)]
        details = None
        if request.args.get("operations") == "1":
            from devicekit.services.workflow_overview import summaries
            details = summaries(_workspace_id())
        for automation in automations:
            automation["host_only"] = workflow_screen.host_only(client, automation)
            if details is not None and automation["id"] in details:
                automation["operations"] = details[automation["id"]]
        return jsonify({'automations': automations, 'count': len(automations)})

    @bp.route('/automations', methods=['POST'])
    @require_scope('automations:write')
    def automations_create():
        data = request.get_json(silent=True) or {}
        name = data.get('name', '')
        if not name:
            return jsonify({'error': 'Name is required'}), 400
        graph = data.get('graph')
        if graph is not None:
            check = client.validate_workflow_doc(graph)
            if not check['ok']:
                return jsonify({'error': '; '.join(check['errors'])}), 400
        automation = client.create_automation(
            name=name,
            description=data.get('description', ''),
            steps=data.get('steps', []),
            tags=data.get('tags', []),
            workspace_id=_workspace_id(),   # born into the active workspace, if any
            graph=graph,                    # a tramo WorkflowDoc (plan 22), or None
        )
        return jsonify(automation), 201

    @bp.route('/automations/<automation_id>')
    @require_scope('automations:read')
    def automations_get(automation_id):
        automation = client.get_automation(automation_id)
        if automation:
            return jsonify(automation)
        return jsonify({'error': 'Automation not found'}), 404

    @bp.route('/automations/<automation_id>', methods=['PUT'])
    @require_scope('automations:write')
    def automations_update(automation_id):
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify(error="Expected workflow fields"), 400
        try:
            result = client.update_automation(automation_id, data)
        except template_catalog.ReviewChanged:
            raise
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if result is None:
            return jsonify({'error': 'Automation not found'}), 404
        return jsonify({**result, "fingerprint": template_catalog.fingerprint(result)})

    @bp.get('/automations/<automation_id>/ordered')
    @require_scope('automations:read')
    def ordered_view(automation_id):
        from devicekit.workflow.ordered import inspect_order
        doc = client.get_automation(automation_id)
        if doc is None:
            return jsonify(error="Automation not found"), 404
        return jsonify({**doc, **inspect_order(doc), "fingerprint": template_catalog.fingerprint(doc)})

    @bp.post('/automations/<automation_id>/ordered/preview')
    @require_scope('automations:write')
    def ordered_preview(automation_id):
        from devicekit.workflow.ordered import apply_order
        doc = client.get_automation(automation_id)
        if doc is None:
            return jsonify(error="Automation not found"), 404
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data.get("fingerprint") != template_catalog.fingerprint(doc):
            raise template_catalog.ReviewChanged("The workflow changed. Reload it before testing.")
        if doc.get("graph") is None:
            return jsonify(error="Only graph workflows need a list projection"), 400
        try:
            return jsonify(graph=apply_order(doc, data.get("steps")))
        except template_catalog.ReviewChanged:
            raise
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.route('/automations/<automation_id>', methods=['DELETE'])
    @require_scope('automations:write')
    def automations_delete(automation_id):
        if client.delete_automation(automation_id):
            return '', 204
        return jsonify({'error': 'Automation not found'}), 404

    # ── Workflow graph (plan 22) ──
    @bp.route('/automations/node-pack')
    @require_scope('automations:read')
    def automations_node_pack():
        return jsonify(client.get_node_pack(step_types=editor_actions()))

    @bp.route('/automations/<automation_id>/graph')
    @require_scope('automations:read')
    def automations_graph_get(automation_id):
        result = client.get_automation_graph(automation_id)
        if result is None:
            return jsonify({'error': 'Automation not found'}), 404
        return jsonify(result)

    @bp.route('/automations/<automation_id>/graph', methods=['PUT'])
    @require_scope('automations:write')
    def automations_graph_save(automation_id):
        data = request.get_json(silent=True) or {}
        doc = data.get('graph', data if data.get('nodes') is not None else None)
        if not isinstance(doc, dict):
            return jsonify({'error': 'graph document is required'}), 400
        try:
            result = client.save_automation_graph(automation_id, doc, data.get("fingerprint"))
        except template_catalog.ReviewChanged:
            raise
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        if result is None:
            return jsonify({'error': 'Automation not found'}), 404
        return jsonify({**result, "fingerprint": template_catalog.fingerprint(result)})

    @bp.route('/automations/<automation_id>/validate', methods=['POST'])
    @require_scope('automations:read')
    def automations_graph_validate(automation_id):
        data = request.get_json(silent=True) or {}
        doc = data.get('graph')
        if not isinstance(doc, dict):
            stored = client.get_automation_graph(automation_id)
            if stored is None:
                return jsonify({'error': 'Automation not found'}), 404
            doc = stored['graph']
        return jsonify(client.validate_workflow_doc(doc))

    from devicekit.routes import workflow_approvals, workflow_feeds, workflow_samples
    workflow_approvals.register(bp, client, _workspace_id)
    workflow_feeds.register(bp, _workspace_id)
    workflow_samples.register(bp, client, _workspace_id)

    @bp.post('/automations/<automation_id>/rehearsal')
    @require_scope('automations:run')
    def workflow_rehearsal(automation_id):
        from devicekit.services.rehearsal import request_run
        doc = client.get_automation(automation_id)
        if doc is None or doc.get("workspace_id") != _workspace_id():
            return jsonify(error="Unknown workflow"), 404
        try:
            result, status = request_run(client, doc, request.get_json(silent=True))
            return jsonify(result), status
        except (template_catalog.ReviewChanged, workflow_screen.AssignmentConflict):
            raise
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    # ── Triggers (plan 22 part 4) ──
    @bp.route('/hooks/<token>', methods=['POST'])
    @limiter.limit('30 per minute')
    def webhook_trigger(token):
        # Public by design: the unguessable token in the URL *is* the auth (the gate
        # exempts /hooks/). Unknown tokens 404 without leaking which automations exist.
        body = request.get_json(silent=True)
        if body is None and request.data:
            body = request.get_data(as_text=True)
        try:
            run_record = client.handle_webhook_trigger(
                token, body=body, query=request.args.to_dict(),
                headers=dict(request.headers))
            return jsonify({'run_id': run_record['id'],
                            'status': run_record['status']}), 201
        except LookupError:
            return jsonify({'error': 'Not found'}), 404
        except ValueError as e:
            return jsonify({'error': str(e)}), 404
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/<automation_id>/webhook-token')
    @require_scope('automations:write')
    def webhook_token_get(automation_id):
        if not client.get_automation(automation_id):
            return jsonify({'error': 'Automation not found'}), 404
        token = client.get_webhook_token(automation_id)
        return jsonify({'token': token, 'url': f'/hooks/{token}' if token else None})

    @bp.route('/automations/<automation_id>/webhook-token', methods=['POST'])
    @require_scope('automations:write')
    def webhook_token_create(automation_id):
        rotate = bool((request.get_json(silent=True) or {}).get('rotate'))
        token = client.ensure_webhook_token(automation_id, rotate=rotate)
        if token is None:
            return jsonify({'error': 'Automation not found'}), 404
        return jsonify({'token': token, 'url': f'/hooks/{token}'}), 201

    @bp.route('/automations/<automation_id>/webhook-token', methods=['DELETE'])
    @require_scope('automations:write')
    def webhook_token_revoke(automation_id):
        if client.revoke_webhook_token(automation_id):
            return '', 204
        return jsonify({'error': 'Automation not found'}), 404

    @bp.route('/automations/<automation_id>/run', methods=['POST'])
    @require_scope('automations:run')
    def automations_run(automation_id):
        data = request.get_json(silent=True) or {}
        device_id = data.get('device_id')
        if not device_id:
            # Graph automations may run deviceless (fan-out/trigger nodes carry their
            # own targeting); linear step runs still need a bound device.
            automation = client.get_automation(automation_id)
            if not automation:
                return jsonify({'error': 'Automation not found'}), 404
            if not (automation.get('graph') or automation.get('phone_assignment') or
                    (automation.get('template_source') or {}).get('device') or workflow_screen.host_only(client, automation)):
                return jsonify({'error': 'device_id is required'}), 400
        self_heal = bool(data.get('self_heal', False))
        try:
            options = {'expected_fingerprint': data['fingerprint']} if 'fingerprint' in data else {}
            run_record = client.execute_automation(automation_id, device_id, self_heal=self_heal, **options)
            return jsonify(run_record), 201
        except (workflow_screen.AssignmentConflict, template_catalog.ReviewChanged) as e:
            return jsonify(error=str(e)), 409
        except ValueError as e:
            return jsonify({'error': str(e)}), 400 if client.get_automation(automation_id) else 404
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/runs')
    @require_scope('automations:read')
    def automation_runs_list():
        automation_id = request.args.get('automation_id')
        device_id = request.args.get('device_id')
        try:
            limit = int(request.args.get('limit', 50))
            offset = int(request.args.get('offset', 0))
        except ValueError:
            return jsonify(error="Use whole numbers for the history limit and offset."), 400
        if limit < 0 or offset < 0:
            return jsonify(error="Use a nonnegative history limit and offset."), 400
        runs = client.list_automation_runs(
            automation_id=automation_id,
            device_id=device_id,
            limit=limit,
            owner_scope=run_reviews.owner_scope(_workspace_id()),
            compact=request.args.get("compact") == "1", offset=offset,
        )
        return jsonify({'runs': runs, 'count': len(runs)})

    @bp.route('/automations/runs/<run_id>')
    @require_scope('automations:read')
    def automation_runs_get(run_id):
        run = client.get_automation_run(run_id)
        if run:
            return jsonify({**run, "run_limits": run_limits.usage(run)})
        return jsonify({'error': 'Run not found'}), 404

    @bp.route('/automations/runs/<run_id>/cancel', methods=['POST'])
    @require_scope('automations:run')
    def automation_runs_cancel(run_id):
        if client.cancel_automation_run(run_id):
            return jsonify({'status': 'cancelling'})
        return jsonify({'error': 'Run not found or already finished'}), 404

    @bp.get('/automations/run-reviews')
    @require_scope('automations:read')
    def review_inbox():
        try:
            return jsonify(run_reviews.inbox(_workspace_id(), request.args.get('state', 'open'),
                                             int(request.args.get('limit', 25)), int(request.args.get('offset', 0))))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.post('/automations/runs/<run_id>/review')
    @require_scope('automations:write')
    def resolve_run_review(run_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Expected a review observation."), 400
        principal = getattr(g, 'principal', None)
        actor = (getattr(principal, 'user_id', None) or getattr(principal, 'api_key_id', None)
                 or getattr(principal, 'kind', 'local'))
        try:
            return jsonify(run_reviews.resolve(run_id, _workspace_id(), actor, data.get('decision'), data.get('note')))
        except run_reviews.AlreadyReviewed as exc:
            return changed(exc)
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    # ── Recording ──
    def recording_owner():
        from devicekit.routes.workflow_approvals import _actor
        return (_workspace_id(), _actor())

    @bp.route('/automations/record/start', methods=['POST'])
    @require_scope('automations:write')
    def automation_record_start():
        data = request.get_json(silent=True) or {}
        device_id = data.get('device_id')
        if not isinstance(device_id,str) or not device_id.strip():
            return jsonify({'error': 'device_id is required'}), 400
        try:
            session = client.start_recording(device_id, owner=recording_owner(), pin=data.get("semantic") is True)
            return jsonify(session), 201
        except workflow_screen.ScreenUnavailable as e:
            return jsonify(error=str(e)), 409
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/record/stop', methods=['POST'])
    @require_scope('automations:write')
    def automation_record_stop():
        data = request.get_json(silent=True) or {}
        session_id = data.get('session_id')
        if not isinstance(session_id,str) or not session_id:
            return jsonify({'error': 'session_id is required'}), 400
        try:
            if "save_as" in data:
                name = data["save_as"]
                if not isinstance(name,str) or not 1 <= len(name.strip()) <= 120:
                    return jsonify(error="Use a recording name of 1 to 120 characters."), 400
                return jsonify(client.finish_recording(session_id,recording_owner(),name.strip()))
            steps = client.stop_recording(session_id, owner=recording_owner())
            return jsonify({'steps': steps})
        except (LookupError, ValueError) as e:
            return jsonify({'error': str(e)}), 404
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/record/action', methods=['POST'])
    @require_scope('automations:write')
    def automation_record_action():
        data = request.get_json(silent=True) or {}
        session_id = data.get('session_id')
        action = data.get('action')
        if not isinstance(session_id,str) or not isinstance(action,dict) or action.get("type") not in {"tap","swipe","press","type_text"}:
            return jsonify({'error': 'session_id and action are required'}), 400
        try:
            count = client.record_action(session_id, action, owner=recording_owner())
            return jsonify({'count': count})
        except LookupError as e:
            return jsonify({'error': str(e)}), 404
        except ValueError as e:
            return jsonify(error=str(e)), 400
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.post('/automations/record/<session_id>/tap')
    @require_scope('automations:write')
    @require_scope('devices:command')
    def record_phone_tap(session_id):
        from devicekit.services import input_recording
        try:
            with client.recording_session(session_id, recording_owner()) as session:
                return jsonify(input_recording.tap(client, session, request.get_json(silent=True)))
        except LookupError as e:
            return jsonify(error=str(e)), 404
        except (workflow_screen.ScreenUnavailable, template_catalog.ReviewChanged) as e:
            return jsonify(error=str(e)), 409
        except ValueError as e:
            return jsonify(error=str(e)), 400

    # ── Schedules ──
    @bp.route('/automations/schedules')
    @require_scope('automations:read')
    def automation_schedules_list():
        automation_id = request.args.get('automation_id')
        schedules = visible_records(client.list_schedules(automation_id=automation_id))
        return jsonify({'schedules': schedules, 'count': len(schedules)})

    @bp.route('/automations/schedules', methods=['POST'])
    @require_scope('automations:write')
    def automation_schedules_create():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Expected a schedule object."), 400
        automation_id = data.get('automation_id')
        device_id = data.get('device_id')
        interval_minutes = data.get('interval_minutes')
        if not automation_id or not device_id or not interval_minutes:
            return jsonify({'error': 'automation_id, device_id and interval_minutes are required'}), 400
        try:
            schedule = client.create_schedule(
                automation_id=automation_id,
                device_id=device_id,
                interval_minutes=interval_minutes,
                enabled=data.get('enabled', True),
            )
            return jsonify(schedule), 201
        except (workflow_screen.AssignmentConflict, template_catalog.ReviewChanged) as e:
            return changed(e)
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/schedules/<schedule_id>', methods=['PUT'])
    @require_scope('automations:write')
    def automation_schedules_update(schedule_id):
        try:
            result = client.update_schedule(schedule_id, request.get_json(silent=True))
        except (workflow_screen.AssignmentConflict, template_catalog.ReviewChanged) as exc:
            return changed(exc)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if result is None:
            return jsonify({'error': 'Schedule not found'}), 404
        return jsonify(result)

    @bp.route('/automations/schedules/<schedule_id>', methods=['DELETE'])
    @require_scope('automations:write')
    def automation_schedules_delete(schedule_id):
        if client.delete_schedule(schedule_id):
            return '', 204
        return jsonify({'error': 'Schedule not found'}), 404

    # ── Failure Screenshots ──
    @bp.route('/automations/runs/<run_id>/screenshots/<int:step_index>')
    @require_scope('automations:read')
    def automation_run_screenshot(run_id, step_index):
        run = client.get_automation_run(run_id)
        if not run:
            return jsonify({'error': 'Run not found'}), 404
        step_results = run.get('step_results', [])
        if step_index < 0 or step_index >= len(step_results):
            return jsonify({'error': 'Step index out of range'}), 404
        screenshot_b64 = step_results[step_index].get('failure_screenshot')
        if not screenshot_b64:
            return jsonify({'error': 'No failure screenshot for this step'}), 404
        import base64
        data = base64.b64decode(screenshot_b64)
        return Response(data, mimetype='image/png')

    # ── Clone / Export / Import ──
    @bp.route('/automations/<automation_id>/clone', methods=['POST'])
    @require_scope('automations:write')
    def automations_clone(automation_id):
        data = request.get_json(silent=True) or {}
        try:
            cloned = client.clone_automation(automation_id, new_name=data.get('name'))
            return jsonify(cloned), 201
        except ValueError as e:
            return jsonify({'error': str(e)}), 404
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/<automation_id>/export')
    @require_scope('automations:read')
    def automations_export(automation_id):
        try:
            exported = client.export_automation(automation_id)
            return jsonify(exported)
        except ValueError as e:
            return jsonify({'error': str(e)}), 404
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/import', methods=['POST'])
    @require_scope('automations:write')
    def automations_import():
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict) or not data.get('name'):
            return jsonify({'error': 'name is required'}), 400
        try:
            automation = client.import_automation(data, workspace_id=_workspace_id())
            return jsonify(automation), 201
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    # ── NL Automation (AI-powered) ──
    @bp.route('/automations/generate', methods=['POST'])
    @require_scope('automations:write')
    def automations_generate():
        data = request.get_json(silent=True) or {}
        description = data.get('description', '')
        if not description:
            return jsonify({'error': 'description is required'}), 400
        device_id = data.get('device_id')
        try:
            result = client.generate_automation_steps(description, device_id=device_id)
            return jsonify(result)
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/refine-step', methods=['POST'])
    @require_scope('automations:write')
    def automations_refine_step():
        data = request.get_json(silent=True) or {}
        step = data.get('step')
        instruction = data.get('instruction', '')
        if not step or not instruction:
            return jsonify({'error': 'step and instruction are required'}), 400
        device_id = data.get('device_id')
        try:
            refined = client.refine_step(step, instruction, device_id=device_id)
            return jsonify(refined)
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/automations/<automation_id>/explain')
    @require_scope('automations:read')
    def automations_explain(automation_id):
        try:
            result = client.explain_automation(automation_id)
            if 'error' in result and result['error'] == 'Automation not found':
                return jsonify(result), 404
            return jsonify(result)
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @bp.route('/devices/<device_id>/ui-hierarchy')
    @require_scope('devices:read')
    def device_ui_hierarchy(device_id):
        try:
            hierarchy = client.fetch_ui_hierarchy(device_id)
            if hierarchy:
                return jsonify(hierarchy)
            return jsonify({'error': 'Could not fetch UI hierarchy'}), 500
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    return bp
