from core.choices import JobStatusChoices
from core.models import Job
from django.db import connection, models, transaction
from netbox.jobs import JobRunner, system_job

from .settings import get_settings
from .simulation import SinglePointOfFailure, single_points_of_failure, spof_from_data, spof_to_data

# The shape of the stored result; the page ignores a result of another shape until the next run replaces it.
RESULT_FORMAT = 2

# A PostgreSQL advisory lock: the check for a waiting run and the queueing of a new one are one step for every process.
RUN_LOCK = 7_301_846_202


@system_job(interval=get_settings().spof_interval)
class SinglePointsOfFailureJob(JobRunner):
    """One failure simulation per candidate is too slow for a page, so a background worker runs them and keeps the result."""

    class Meta:
        name = "Single points of failure"

    def run(self, *args, **kwargs) -> None:
        spofs = single_points_of_failure()
        self.job.data = {"format": RESULT_FORMAT, "spofs": [spof_to_data(spof) for spof in spofs]}
        self.logger.info(f"{len(spofs)} single points of failure")
        # NetBox keeps its jobs for months and a result grows with the network, but the page reads the last one only.
        # The previous result stays until the next run, because this one is saved after this method.
        self.get_jobs().filter(data__isnull=False).exclude(pk__in=_results().values("pk")[:1]).update(data=None)


def _results() -> models.QuerySet:
    """The completed runs with a result that the page can read, the last one first."""
    return (
        SinglePointsOfFailureJob.get_jobs()
        .filter(status=JobStatusChoices.STATUS_COMPLETED, data__format=RESULT_FORMAT)
        .order_by("-completed")
    )


def latest_result() -> tuple[Job | None, list[SinglePointOfFailure]]:
    """The last completed run and its single points of failure."""
    job = _results().first()
    return job, [spof_from_data(data) for data in job.data["spofs"]] if job else []


def pending_run() -> Job | None:
    """A run waiting for a worker or running now; the next periodic run is scheduled, not pending."""
    statuses = (JobStatusChoices.STATUS_PENDING, JobStatusChoices.STATUS_RUNNING)
    return SinglePointsOfFailureJob.get_jobs().filter(status__in=statuses).order_by("created").first()


def request_run(user) -> Job:
    """The waiting or running run, or a new one: two requests at the same moment queue a single run."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [RUN_LOCK])
        return pending_run() or SinglePointsOfFailureJob.enqueue(user=user)


def failed_run(result: Job | None) -> Job | None:
    """The last run that ended in an error, when it is newer than the result on the page."""
    runs = SinglePointsOfFailureJob.get_jobs().filter(status__in=(JobStatusChoices.STATUS_ERRORED, JobStatusChoices.STATUS_FAILED))
    if result is not None:
        runs = runs.filter(completed__gt=result.completed)
    return runs.order_by("-completed").first()


def next_run() -> Job | None:
    return SinglePointsOfFailureJob.get_jobs().filter(status=JobStatusChoices.STATUS_SCHEDULED).order_by("scheduled").first()
