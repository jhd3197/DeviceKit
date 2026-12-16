"""Health check route."""
import os
import time

from flask import Blueprint, jsonify
from devicekit import __version__


def make_blueprint(client, limiter):
    bp = Blueprint('health', __name__)

    @bp.route('/health')
    def health():
        return jsonify(status='ok', timestamp=time.time(), version=os.getenv('DEVICEKIT_HOST_VERSION', __version__))

    return bp
