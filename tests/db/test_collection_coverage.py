"""PostgreSQL collection coverage regressions."""

import pytest
from helpers.persistence import sql
from helpers.workflows import candidate_for, claimed, decision

pytestmark = pytest.mark.anyio


async def test_reused_job_reservation_preserves_saved_coverage_fields(database):
    job, _ = await claimed(database)
    await sql(
        """UPDATE collection_jobs SET collection_coverage = '{"checked":1}'::jsonb,
        collection_method_summary = '[{"method":"html","status":"running"}]'::jsonb
        WHERE id = %s""",
        (job["id"],),
    )
    candidate = await candidate_for(database, "bob")
    completion = await database.complete_candidate_classification(
        candidate["id"], "bob", decision()
    )
    assert not completion.collection.created
    assert completion.collection.job["id"] == job["id"]
    assert completion.collection.job["coverage"] == {"checked": 1}
    assert completion.collection.job["method_attempts"] == [{"method": "html", "status": "running"}]
