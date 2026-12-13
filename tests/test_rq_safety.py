"""RQ hardening: JSON payloads only, and the worker resolves no callable outside the allow-list."""
import pickle

import pytest
from rq.exceptions import DeserializationError
from rq.serializers import JSONSerializer

from app.extensions import get_redis
from app.jobs import core
from app.jobs.rq_safety import SafeJob, UntrustedJobError


def test_queue_uses_json_and_safe_job(app):
    with app.app_context():
        queue = core._queue()
        assert queue.serializer is JSONSerializer
        assert queue.job_class is SafeJob


def test_allow_listed_callable_resolves(app):
    with app.app_context():
        job = SafeJob.create(core.run_job, args=[1], connection=get_redis(), serializer=JSONSerializer)
        assert job.func_name == "app.jobs.core.run_job"
        assert job.func is core.run_job


@pytest.mark.parametrize("name", ["os.system", "subprocess.call", "builtins.eval"])
def test_foreign_callable_is_refused(app, name):
    with app.app_context():
        job = SafeJob.create(name, args=["true"], connection=get_redis(), serializer=JSONSerializer)
        with pytest.raises(UntrustedJobError):
            _ = job.func


def test_pickled_payload_is_not_loaded(app):
    """A pickle written straight into Redis is never unpickled by the JSON serializer."""
    with app.app_context():
        job = SafeJob(connection=get_redis(), serializer=JSONSerializer)
        job.data = pickle.dumps(("os.system", None, ["true"], {}))
        with pytest.raises(DeserializationError):
            _ = job.func_name


def test_callbacks_are_ignored(app):
    with app.app_context():
        job = SafeJob.create(core.run_job, args=[1], connection=get_redis(), serializer=JSONSerializer)
        job._success_callback_name = "os.system"
        job._failure_callback_name = "os.system"
        job._stopped_callback_name = "os.system"
        assert job.success_callback is None
        assert job.failure_callback is None
        assert job.stopped_callback is None
