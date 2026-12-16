"""Jobs routes — inspect and control the unified job system (plan 05).

Read/observe background work (recent + failed jobs, per-status/kind stats) and act on it
(retry a failed job, cancel a pending one). Also exposes the DB-defined schedules so an
operator can see cadence and run one on demand. List envelopes follow the house convention
(``{'jobs': [...], 'count': N}``); errors are ``{'error': msg}, status``.
"""
from flask import Blueprint, g, jsonify, request
from devicekit.jobs.visibility import allowed_scopes


def make_blueprint(client, limiter):
    bp = Blueprint('jobs', __name__)

    @bp.before_request
    def job_access():
        action = {"GET":"read", "HEAD":"read", "PUT":"write", "POST":"run"}.get(request.method)
        if not action:
            return None
        g.job_scopes = allowed_scopes(getattr(g, "principal", None), action)
        if not g.job_scopes:
            return jsonify(error="This account does not have permission for these jobs."), 403

    # ── Jobs ──
    @bp.route('/jobs')
    def jobs_list():
        status = request.args.get('status')
        kind = request.args.get('kind')
        owner_type = request.args.get('owner_type')
        owner_id = request.args.get('owner_id')
        q = request.args.get('q')
        try:
            limit = int(request.args.get('limit', 50))
            offset = int(request.args.get('offset', 0))
            if not 1 <= limit <= 250 or offset < 0:
                raise ValueError()
        except ValueError:
            return jsonify(error="Use a limit from 1 to 250 and a nonnegative offset."), 400
        jobs = client.list_jobs(
            status=status, kind=kind, owner_type=owner_type, owner_id=owner_id,
            q=q, limit=limit, offset=offset, scopes=g.job_scopes,
        )
        total = client.count_jobs(
            status=status, kind=kind, owner_type=owner_type, owner_id=owner_id, q=q, scopes=g.job_scopes,
        )
        return jsonify({'jobs': jobs, 'count': len(jobs), 'total': total})

    @bp.route('/jobs/stats')
    def jobs_stats():
        return jsonify(client.job_stats(scopes=g.job_scopes))

    @bp.route('/jobs/<job_id>')
    def jobs_get(job_id):
        job = client.get_job(job_id, scopes=g.job_scopes)
        if job:
            return jsonify(job)
        return jsonify({'error': 'Job not found'}), 404

    @bp.route('/jobs/<job_id>/retry', methods=['POST'])
    def jobs_retry(job_id):
        from devicekit.jobs.service import RetryConflict
        try:
            job = client.retry_job(job_id, scopes=g.job_scopes)
        except RetryConflict as exc:
            return jsonify(error=str(exc)), 409
        if job is None:
            return jsonify({'error': 'Job not found'}), 404
        return jsonify(job)

    @bp.route('/jobs/<job_id>/cancel', methods=['POST'])
    def jobs_cancel(job_id):
        job = client.cancel_job(job_id, scopes=g.job_scopes)
        if job is None:
            return jsonify({'error': 'Job not found'}), 404
        return jsonify(job)

    # ── Scheduled jobs ──
    @bp.route('/jobs/schedules')
    def scheduled_jobs_list():
        owner_type = request.args.get('owner_type')
        owner_id = request.args.get('owner_id')
        schedules = client.list_scheduled_jobs(owner_type=owner_type, owner_id=owner_id, scopes=g.job_scopes)
        return jsonify({'schedules': schedules, 'count': len(schedules)})

    @bp.route('/jobs/schedules/<int:scheduled_job_id>/run', methods=['POST'])
    def scheduled_jobs_run(scheduled_job_id):
        job = client.run_scheduled_job_now(scheduled_job_id, scopes=g.job_scopes)
        if job is None:
            return jsonify({'error': 'Schedule not found'}), 404
        return jsonify(job), 201

    @bp.route('/jobs/schedules/<int:scheduled_job_id>', methods=['PUT'])
    def scheduled_jobs_update(scheduled_job_id):
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict) or type(data.get('enabled')) is not bool:
            return jsonify({'error': 'enabled must be true or false'}), 400
        sched = client.set_scheduled_job_enabled(scheduled_job_id, data['enabled'], scopes=g.job_scopes)
        if sched is None:
            return jsonify({'error': 'Schedule not found'}), 404
        return jsonify(sched)

    return bp
