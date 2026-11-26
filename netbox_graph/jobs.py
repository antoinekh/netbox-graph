from core.choices import JobStatusChoices
from core.models import Job
from netbox.jobs import JobRunner, system_job

from .settings import get_settings
from .simulation import SinglePointOfFailure, single_points_of_failure, spof_from_data, spof_to_data

# The shape of the stored result; the page ignores a result of another shape until the next run replaces it.
RESULT_FORMAT = 2


@system_job(interval=get_settings().spof_interval)
class SinglePointsOfFailureJob(JobRunner):
    """One failure simulation per candidate is too slow for a page, so a background worker runs them and keeps the result."""

    class Meta:
        name = "Single points of failure"

    def run(self, *args, **kwargs) -> None:
        spofs = single_points_of_failure()
        self.job.data = {"format": RESULT_FORMAT, "spofs": [spof_to_data(spof) for spof in spofs]}
        self.logger.info(f"{len(spofs)} single points of failure")


def latest_result() -> tuple[Job | None, list[SinglePointOfFailure]]:
    """The last completed run and its single points of failure."""
    job = (
        SinglePointsOfFailureJob.get_jobs()
        .filter(status=JobStatusChoices.STATUS_COMPLETED, data__format=RESULT_FORMAT)
        .order_by("-completed")
        .first()
    )
    return job, [spof_from_data(data) for data in job.data["spofs"]] if job else []


def pending_run() -> Job | None:
    """A run waiting for a worker or running now; the next periodic run is scheduled, not pending."""
    statuses = (JobStatusChoices.STATUS_PENDING, JobStatusChoices.STATUS_RUNNING)
    return SinglePointsOfFailureJob.get_jobs().filter(status__in=statuses).order_by("created").first()


def next_run() -> Job | None:
    return SinglePointsOfFailureJob.get_jobs().filter(status=JobStatusChoices.STATUS_SCHEDULED).order_by("scheduled").first()
